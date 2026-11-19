"""The temporary POST /fitbox endpoint, with Storage mocked (no network, no lifespan)."""

import importlib
import re

import httpx
import pytest
from fastapi.testclient import TestClient

CODE = "test-code"
FAKE_ENV = {
    "ANTHROPIC_API_KEY": "x",
    "DATABASE_URL": "postgresql://u:p@127.0.0.1:1/db",
    "SUPABASE_URL": "https://abc.supabase.co",
    "SUPABASE_SECRET_KEY": "sb_secret_x",
    "DEMO_ACCESS_CODE": CODE,
    "DAILY_BUDGET_USD": "1",
}
BOX = {"shape": "box", "length_mm": 1000, "width_mm": 500, "height_mm": 750}


@pytest.fixture
def uploads(monkeypatch):
    """Yield (client, uploaded requests, set_status)."""
    for name, value in FAKE_ENV.items():
        monkeypatch.setenv(name, value)
    main = importlib.reload(importlib.import_module("app.main"))

    seen: list[httpx.Request] = []
    status = {"code": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status["code"], json={"message": "nope"})

    mock = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    main.app.dependency_overrides[main.get_http] = lambda: mock
    yield TestClient(main.app), seen, status
    main.app.dependency_overrides.clear()


def test_requires_access_code(uploads):
    client, seen, _ = uploads
    assert client.post("/fitbox", json=BOX).status_code == 403
    assert client.post("/fitbox", json=BOX, headers={"x-access-code": "wrong"}).status_code == 403
    assert seen == []


def test_box_is_built_and_uploaded(uploads):
    client, seen, _ = uploads
    response = client.post("/fitbox", json=BOX, headers={"x-access-code": CODE})
    assert response.status_code == 200
    body = response.json()
    assert re.fullmatch(
        r"https://abc\.supabase\.co/storage/v1/object/public/fitboxes/test/[0-9a-f-]{36}\.glb", body["url"]
    )
    assert body["path"].startswith("fitboxes/test/")
    (request,) = seen
    assert request.content[:4] == b"glTF"
    assert request.headers["content-type"] == "model/gltf-binary"


def test_cylinder_is_accepted(uploads):
    client, _, _ = uploads
    cylinder = {"shape": "cylinder", "diameter_mm": 3050, "height_mm": 760}
    assert client.post("/fitbox", json=cylinder, headers={"x-access-code": CODE}).status_code == 200


@pytest.mark.parametrize("body", [
    {**BOX, "width_mm": 0},
    {**BOX, "height_mm": 60_000},
    {"shape": "cylinder", "length_mm": 1, "width_mm": 1, "height_mm": 1},
    {"shape": "cone", "height_mm": 1},
])
def test_rejects_invalid_requests(uploads, body):
    client, seen, _ = uploads
    assert client.post("/fitbox", json=body, headers={"x-access-code": CODE}).status_code == 422
    assert seen == []


def test_storage_failure_is_502(uploads):
    client, _, status = uploads
    status["code"] = 400
    response = client.post("/fitbox", json=BOX, headers={"x-access-code": CODE})
    assert response.status_code == 502
    assert "HTTP 400" in response.json()["detail"]
