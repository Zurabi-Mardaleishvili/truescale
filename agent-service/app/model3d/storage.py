"""Where generated models live: the public `models` bucket in Supabase Storage.

    models/<scan_id>.glb      the model scaled to that scan's confirmed size (shown in AR)
    models/raw/<scan_id>.glb  the optimised model before scaling, kept so a later scan of
                              the same product can reuse it at its own size
Uploads and downloads retry timeouts, 429 and 5xx, at most 3 attempts (plan 3.7).
"""

from collections.abc import Callable
from typing import Protocol

import httpx

from app.config import Settings
from app.graph.retry import with_retries
from app.storage.supabase import download_public, upload_bytes

MODELS_BUCKET = "models"

OnRetry = Callable[[int, BaseException], None]


def model_path(scan_id: str) -> str:
    return f"{scan_id}.glb"


def raw_model_path(scan_id: str) -> str:
    return f"raw/{scan_id}.glb"


class ModelFiles(Protocol):
    async def upload(self, path: str, data: bytes, on_retry: OnRetry) -> str: ...
    async def download(self, path: str, on_retry: OnRetry) -> bytes: ...


class SupabaseModelFiles:
    def __init__(self, http: httpx.AsyncClient, settings: Settings) -> None:
        self._http = http
        self._url = settings.supabase_url
        self._key = settings.supabase_secret_key

    async def upload(self, path: str, data: bytes, on_retry: OnRetry) -> str:
        """Upload a GLB (model/gltf-binary) and return its public URL."""
        return await with_retries(
            lambda: upload_bytes(self._http, self._url, self._key, MODELS_BUCKET, path, data), on_retry
        )

    async def download(self, path: str, on_retry: OnRetry) -> bytes:
        return await with_retries(lambda: download_public(self._http, self._url, MODELS_BUCKET, path), on_retry)
