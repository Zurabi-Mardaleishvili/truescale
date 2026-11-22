"""HFSpaceProvider with a fake gradio Client: no network, no GPU."""

import asyncio
import concurrent.futures
import io
import logging
import time
from pathlib import Path

import httpx
import pytest
from gradio_client.exceptions import AppError, AuthenticationError
from gradio_client.utils import QueueError
from PIL import Image

from app.model3d.providers import base
from app.model3d.providers.hf_space import (
    DECIMATION_TARGET,
    TEXTURE_SIZE,
    HFSpaceProvider,
    as_png,
    reason_for,
    redact,
)

TOKEN = "hf_SECRET_token_value"
GLB = b"glTF-fake-model"


def jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), (200, 10, 10)).save(buffer, format="JPEG")
    return buffer.getvalue()


class FakeJob:
    def __init__(self, outcome, delay_s: float = 0.0):
        self.outcome, self.delay_s, self.cancelled = outcome, delay_s, False

    def result(self, timeout=None):
        if self.delay_s > (timeout or 0):
            time.sleep(timeout)
            raise concurrent.futures.TimeoutError()
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    def cancel(self):
        self.cancelled = True
        return True


class FakeClient:
    """Plays the Space: records each call and writes the GLB into download_files."""

    instances: list["FakeClient"] = []

    def __init__(self, space, token=None, verbose=True, download_files=None, analytics_enabled=True, fail=None, slow=None):
        self.space, self.token, self.folder = space, token, Path(download_files)
        self.calls: list[tuple[str, tuple, dict]] = []
        self.fail, self.slow, self.closed = fail or {}, slow or {}, False
        self.jobs: list[FakeJob] = []
        FakeClient.instances.append(self)

    def submit(self, *args, api_name=None, **kwargs):
        self.calls.append((api_name, args, kwargs))
        if api_name in self.fail:
            outcome = self.fail[api_name]
        elif api_name == "/preprocess_image":
            prepared = self.folder / "prepared.png"
            prepared.write_bytes(Path(args[0]["path"]).read_bytes())
            outcome = str(prepared)
        elif api_name == "/image_to_3d":
            outcome = "<div>preview</div>"
        else:
            out = self.folder / "sample.glb"
            out.write_bytes(GLB)
            outcome = (str(out), str(out))
        job = FakeJob(outcome, self.slow.get(api_name, 0.0))
        self.jobs.append(job)
        return job

    def close(self):
        self.closed = True


def provider(quota: float | None = 300.0, timeout_s: float = 5.0, **client_options) -> HFSpaceProvider:
    FakeClient.instances.clear()
    return HFSpaceProvider(
        "microsoft/TRELLIS.2", TOKEN, timeout_s,
        client_factory=lambda *a, **k: FakeClient(*a, **k, **client_options),
        quota_check=lambda: quota,
    )


def test_runs_the_three_space_steps_in_one_session():
    glb = asyncio.run(provider().generate(jpeg()))
    assert glb == GLB
    (client,) = FakeClient.instances
    assert [name for name, _, _ in client.calls] == ["/preprocess_image", "/image_to_3d", "/extract_glb"]
    assert client.token == TOKEN
    assert client.closed


def test_sends_image_bytes_not_a_url():
    asyncio.run(provider().generate(jpeg()))
    (client,) = FakeClient.instances
    _, args, _ = client.calls[0]
    sent = args[0]["path"]
    assert not sent.startswith("http"), "the Space must never fetch the store"
    _, _, kwargs = client.calls[1]
    assert not kwargs["image"]["path"].startswith("http")


def test_asks_for_a_phone_sized_model():
    asyncio.run(provider().generate(jpeg()))
    _, _, kwargs = FakeClient.instances[0].calls[2]
    assert kwargs == {"decimation_target": DECIMATION_TARGET, "texture_size": TEXTURE_SIZE}
    assert DECIMATION_TARGET == 100_000 and TEXTURE_SIZE == 2048


def test_low_quota_is_refused_before_calling_the_space():
    with pytest.raises(base.ProviderError) as error:
        asyncio.run(provider(quota=30).generate(jpeg()))
    assert error.value.reason == base.QUOTA
    assert FakeClient.instances == []


def test_unknown_quota_still_tries():
    assert asyncio.run(provider(quota=None).generate(jpeg())) == GLB


def test_times_out_and_cancels_the_running_job():
    p = provider(timeout_s=0.3, slow={"/image_to_3d": 10.0})
    with pytest.raises(base.ProviderError) as error:
        asyncio.run(p.generate(jpeg()))
    assert error.value.reason == base.TOO_SLOW
    (client,) = FakeClient.instances
    assert client.jobs[-1].cancelled
    assert client.closed


@pytest.mark.parametrize(
    "exc, reason",
    [
        (AppError("You have exceeded your GPU quota (120s requested vs. 40s left)."), base.QUOTA),
        (AppError("ZeroGPU quota exceeded"), base.QUOTA),
        (QueueError("Queue is full! Please try again."), base.BUSY),
        (AppError("No GPU was available after 60s"), base.BUSY),
        (AuthenticationError("Invalid token"), base.REJECTED_TOKEN),
        (ValueError("Could not fetch config for https://microsoft-trellis-2.hf.space"), base.UNAVAILABLE),
        (httpx.ConnectError("boom"), base.UNAVAILABLE),
        (TimeoutError(), base.TOO_SLOW),
        (AppError("CUDA out of memory"), base.FAILED),
    ],
)
def test_space_errors_become_clear_reasons(exc, reason):
    assert reason_for(exc) == reason


def test_a_space_error_is_reported_without_the_token(caplog):
    p = provider(fail={"/image_to_3d": AppError(f"bad request with {TOKEN}")})
    with caplog.at_level(logging.WARNING), pytest.raises(base.ProviderError) as error:
        asyncio.run(p.generate(jpeg()))
    assert error.value.reason == base.FAILED
    assert TOKEN not in caplog.text and TOKEN not in str(error.value)
    assert "[HF_TOKEN]" in caplog.text


def test_redact_and_repr_hide_the_token():
    assert redact(f"Bearer {TOKEN}", TOKEN) == "Bearer [HF_TOKEN]"
    assert redact("nothing", "") == "nothing"
    assert TOKEN not in repr(provider())


def test_photo_is_reencoded_as_png():
    png = as_png(jpeg())
    assert png.startswith(b"\x89PNG")
