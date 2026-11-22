"""TRELLIS.2 on a Hugging Face Space (ZeroGPU), through gradio_client.

The Space's API (checked with Client.view_api on 2026-11-22) keeps the
generated model in the session, so one Client makes three calls in order:
  /preprocess_image  background removal (BRIA RMBG-2.0) and a square crop
  /image_to_3d       the generation itself
  /extract_glb       decimation and texture baking; returns the GLB's path
The photo is uploaded as bytes, so the Space never fetches the store.
gradio_client is synchronous: the calls run in a worker thread, and one
deadline covers all three. HF_TOKEN is never logged (see redact()).
"""

import asyncio
import concurrent.futures
import io
import logging
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from gradio_client import Client, handle_file
from gradio_client.exceptions import AuthenticationError
from gradio_client.utils import QueueError, TooManyRequestsError
from huggingface_hub import HfApi
from PIL import Image

from app.model3d.providers.base import (
    BUSY,
    FAILED,
    QUOTA,
    REJECTED_TOKEN,
    TOO_SLOW,
    UNAVAILABLE,
    ProviderError,
)

log = logging.getLogger(__name__)

# Each GPU function reserves 120 s (@spaces.GPU(duration=120)); ZeroGPU refuses a call
# when less than that is left, so don't start a model that can't finish.
QUOTA_NEEDED_S = 120
SEED = 0  # the same photo gives the same model
RESOLUTION = "1024"  # the Space's default: "512" is faster but blurrier, "1536" too slow for ZeroGPU
DECIMATION_TARGET = 100_000  # faces; the Space's minimum, and about right for phones
TEXTURE_SIZE = 2048
THREAD_GRACE_S = 5.0  # the worker thread notices its own deadline; this only backs it up

_QUOTA_WORDS = ("quota",)
_BUSY_WORDS = ("queue is full", "too many", "no gpu", "gpu is not available", "gpu task aborted", "busy")
_UNAVAILABLE_WORDS = (
    "could not fetch config", "sleeping", "building", "paused", "runtime_error", "runtime error",
    "not found", "does not exist", "connection", "unreachable", "503", "502",
)

ClientFactory = Callable[..., Any]
QuotaCheck = Callable[[], float | None]


def redact(text: str, token: str) -> str:
    return text.replace(token, "[HF_TOKEN]") if token else text


def reason_for(exc: BaseException) -> str:
    """A one-line, user-facing reason for a Space failure."""
    text = str(exc).lower()
    if any(word in text for word in _QUOTA_WORDS):
        return QUOTA
    if isinstance(exc, AuthenticationError) or "401" in text or "unauthorized" in text:
        return REJECTED_TOKEN
    if isinstance(exc, (TooManyRequestsError, QueueError)) or any(word in text for word in _BUSY_WORDS):
        return BUSY
    if isinstance(exc, (TimeoutError, concurrent.futures.TimeoutError)):  # before OSError: a subclass
        return TOO_SLOW
    if isinstance(exc, (httpx.HTTPError, ConnectionError, OSError)) or any(word in text for word in _UNAVAILABLE_WORDS):
        return UNAVAILABLE
    return FAILED  # AppError and anything else the Space raised


def as_png(image: bytes) -> bytes:
    """Re-encode the photo as a clean PNG (no metadata), whatever format the store served."""
    with Image.open(io.BytesIO(image)) as source:
        source.load()
        converted = source.convert("RGBA" if "A" in source.getbands() else "RGB")
    buffer = io.BytesIO()
    converted.save(buffer, format="PNG")
    return buffer.getvalue()


def _first_path(output: Any) -> str:
    """A file output is a path, a (path, ...) tuple, or a {"path": ...} dict, by component."""
    if isinstance(output, (list, tuple)):
        output = output[0]
    if isinstance(output, dict):
        output = output.get("path") or output.get("value")
    if not isinstance(output, str) or not output:
        raise ProviderError(FAILED)
    return output


class HFSpaceProvider:
    name = "hf_space"

    def __init__(
        self,
        space: str,
        token: str,
        timeout_s: float,
        client_factory: ClientFactory = Client,
        quota_check: QuotaCheck | None = None,
    ) -> None:
        self.space = space
        self._token = token
        self.timeout_s = timeout_s
        self._client_factory = client_factory
        self._quota_check = quota_check or self._remaining_quota

    def __repr__(self) -> str:  # never show the token
        return f"HFSpaceProvider(space={self.space!r}, timeout_s={self.timeout_s})"

    def _remaining_quota(self) -> float | None:
        """GPU-seconds left today, or None if Hugging Face won't say."""
        try:
            return float(HfApi(token=self._token).get_zero_gpu_quota().remaining)
        except Exception as exc:  # a fine-grained token may lack billing access: just try
            log.info("ZeroGPU quota check skipped: %s", redact(type(exc).__name__, self._token))
            return None

    async def generate(self, image: bytes) -> bytes:
        remaining = await asyncio.to_thread(self._quota_check)
        if remaining is not None and remaining < QUOTA_NEEDED_S:
            raise ProviderError(QUOTA)
        deadline = time.monotonic() + self.timeout_s
        try:
            async with asyncio.timeout(self.timeout_s + THREAD_GRACE_S):
                return await asyncio.to_thread(self._run, image, deadline)
        except ProviderError:
            raise
        except (TimeoutError, concurrent.futures.TimeoutError):
            raise ProviderError(TOO_SLOW) from None
        except Exception as exc:
            log.warning("3D generation failed on %s: %s", self.space, redact(f"{type(exc).__name__}: {exc}", self._token)[:500])
            raise ProviderError(reason_for(exc)) from None

    def _call(self, client: Any, deadline: float, *args: Any, api_name: str, **kwargs: Any) -> Any:
        job = client.submit(*args, api_name=api_name, **kwargs)
        try:
            return job.result(timeout=max(deadline - time.monotonic(), 0.001))
        except (TimeoutError, concurrent.futures.TimeoutError):
            job.cancel()
            raise

    def _run(self, image: bytes, deadline: float) -> bytes:
        with tempfile.TemporaryDirectory(prefix="truescale-3d-") as folder:
            photo = Path(folder) / "product.png"
            photo.write_bytes(as_png(image))
            client = self._client_factory(
                self.space, token=self._token, verbose=False, download_files=folder, analytics_enabled=False
            )
            try:
                prepared = self._call(client, deadline, handle_file(str(photo)), api_name="/preprocess_image")
                self._call(
                    client, deadline,
                    image=handle_file(_first_path(prepared)), seed=SEED, resolution=RESOLUTION,
                    api_name="/image_to_3d",
                )
                glb = self._call(
                    client, deadline,
                    decimation_target=DECIMATION_TARGET, texture_size=TEXTURE_SIZE,
                    api_name="/extract_glb",
                )
                return Path(_first_path(glb)).read_bytes()
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
