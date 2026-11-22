"""Uploads to (and public downloads from) Supabase Storage over its REST API.

The secret key goes in `apikey`; the Supabase gateway turns it into a
service-role token, so uploads work with public buckets and RLS alike.
The key is never logged or included in errors.
"""

from urllib.parse import quote

import httpx

GLB_CONTENT_TYPE = "model/gltf-binary"
UPLOAD_TIMEOUT_S = 30.0


class StorageError(RuntimeError):
    """A transfer Supabase Storage rejected (`status` set) or that failed in transit (`status` None)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _object_path(bucket: str, path: str) -> str:
    return f"{quote(bucket, safe='')}/{quote(path.lstrip('/'), safe='/')}"


def public_url(supabase_url: str, bucket: str, path: str) -> str:
    return f"{supabase_url.rstrip('/')}/storage/v1/object/public/{_object_path(bucket, path)}"


def _upload_url(supabase_url: str, bucket: str, path: str) -> str:
    return f"{supabase_url.rstrip('/')}/storage/v1/object/{_object_path(bucket, path)}"


def _headers(secret_key: str, content_type: str) -> dict[str, str]:
    return {
        "apikey": secret_key,
        "Authorization": f"Bearer {secret_key}",
        "Content-Type": content_type,
        "x-upsert": "true",
    }


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
        detail = body.get("message") or body.get("error") or ""
    except ValueError:
        detail = response.text[:200]
    return f"Storage upload failed with HTTP {response.status_code}: {detail}".strip()


async def upload_bytes(
    client: httpx.AsyncClient,
    supabase_url: str,
    secret_key: str,
    bucket: str,
    path: str,
    data: bytes,
    content_type: str = GLB_CONTENT_TYPE,
) -> str:
    """Upload (or overwrite) `bucket/path` and return its public URL."""
    try:
        response = await client.post(
            _upload_url(supabase_url, bucket, path),
            content=data,
            headers=_headers(secret_key, content_type),
            timeout=UPLOAD_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        raise StorageError(f"Storage upload failed: {type(exc).__name__}") from None
    if response.is_error:
        raise StorageError(_error_message(response), status=response.status_code)
    return public_url(supabase_url, bucket, path)


async def download_public(client: httpx.AsyncClient, supabase_url: str, bucket: str, path: str) -> bytes:
    """Read `bucket/path` from a public bucket (our own files, e.g. a 3D model to reuse)."""
    try:
        response = await client.get(public_url(supabase_url, bucket, path), timeout=UPLOAD_TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise StorageError(f"Storage download failed: {type(exc).__name__}") from None
    if response.is_error:
        raise StorageError(f"Storage download failed with HTTP {response.status_code}", status=response.status_code)
    return response.content
