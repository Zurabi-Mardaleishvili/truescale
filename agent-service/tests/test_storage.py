import asyncio

import httpx
import pytest

from app.storage.supabase import GLB_CONTENT_TYPE, StorageError, public_url, upload_bytes

SUPABASE_URL = "https://abc.supabase.co/"
KEY = "sb_secret_test-key-must-not-leak"


def upload_with(handler, path: str = "test/x.glb") -> str:
    async def main() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await upload_bytes(client, SUPABASE_URL, KEY, "fitboxes", path, b"glTF...")

    return asyncio.run(main())


def test_upload_sends_upsert_and_content_type_and_returns_public_url():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"Key": "fitboxes/test/x.glb"})

    url = upload_with(handler)
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == "https://abc.supabase.co/storage/v1/object/fitboxes/test/x.glb"
    assert request.headers["content-type"] == GLB_CONTENT_TYPE
    assert request.headers["x-upsert"] == "true"
    assert request.headers["apikey"] == KEY
    assert request.content == b"glTF..."
    assert url == "https://abc.supabase.co/storage/v1/object/public/fitboxes/test/x.glb"


def test_error_includes_status_and_message_but_not_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"statusCode": "404", "error": "Bucket not found", "message": "Bucket not found"})

    with pytest.raises(StorageError) as err:
        upload_with(handler)
    assert "HTTP 400" in str(err.value)
    assert "Bucket not found" in str(err.value)
    assert KEY not in str(err.value)


def test_network_error_becomes_storage_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(StorageError, match="ConnectError"):
        upload_with(handler)


def test_public_url_quotes_path_segments():
    assert public_url("https://abc.supabase.co", "fitboxes", "/a b/c.glb") == (
        "https://abc.supabase.co/storage/v1/object/public/fitboxes/a%20b/c.glb"
    )
