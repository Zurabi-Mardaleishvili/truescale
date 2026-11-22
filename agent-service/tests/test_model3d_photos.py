"""Photo selection for the 3D model: downloads mocked, Haiku faked."""

import asyncio
import base64
import io
import json

import anthropic
import httpx
import pytest
from PIL import Image

from app.graph.nodes.parse import primary_image
from app.llm.claude import Claude
from app.model3d import photos as ph
from app.safety.ssrf import BlockedURL
from app.tools.safe_fetch import BytesResult, FetchError
from tests.claude_fakes import FakeAnthropic, message


def png(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (240, 240, 240)).save(buffer, format="PNG")
    return buffer.getvalue()


def fake_fetch(files: dict[str, object]):
    """url -> bytes (served as image/png), a BytesResult, or an exception to raise."""
    asked: list[tuple[str, int]] = []

    async def fetch(url: str, client: httpx.AsyncClient, max_bytes: int) -> BytesResult:
        asked.append((url, max_bytes))
        value = files[url]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, BytesResult):
            return value
        return BytesResult(url=url, status=200, content_type="image/png", body=value)  # type: ignore[arg-type]

    fetch.asked = asked  # type: ignore[attr-defined]
    return fetch


def download(page, files):
    fetch = fake_fetch(files)

    async def main():
        async with httpx.AsyncClient() as client:
            return await ph.download_photos(page, client, fetch)

    return asyncio.run(main()), fetch


def photo(url: str, width: int = 800, height: int = 800, primary: bool = False) -> ph.Photo:
    return ph.Photo(url=url, data=png(width, height), width=width, height=height, primary=primary)


def pick_reply(number: int, reason: str = "whole sofa on white", stop_reason: str = "end_turn"):
    return message([{"type": "text", "text": json.dumps({"photo": number, "reason": reason})}], stop_reason=stop_reason)


# --- candidates and downloads ----------------------------------------------------


def test_primary_image_is_the_first_json_ld_image():
    assert primary_image(["https://a/1.jpg", "https://a/2.jpg"], ["https://p/0.jpg"]) == "https://a/1.jpg"
    assert primary_image([], ["https://p/0.jpg"]) == "https://p/0.jpg"
    assert primary_image([], []) is None


def test_candidates_are_https_only_main_photo_first_and_capped():
    page = {
        "primary_image": "https://shop.test/main.jpg",
        "images": [
            "http://shop.test/plain-http.jpg", "data:image/png;base64,xx", "https://shop.test/a.jpg",
            "https://shop.test/main.jpg", "https://shop.test/b.jpg", "https://shop.test/c.jpg", "https://shop.test/d.jpg",
        ],
    }
    assert ph.candidate_urls(page) == [
        "https://shop.test/main.jpg", "https://shop.test/a.jpg", "https://shop.test/b.jpg", "https://shop.test/c.jpg",
    ]


def test_downloads_drop_small_broken_and_non_image_files():
    page = {"images": [f"https://shop.test/{n}" for n in ("big", "small", "broken", "html")]}
    found, fetch = download(page, {
        "https://shop.test/big": png(1000, 600),
        "https://shop.test/small": png(1000, 300),  # short side under 512 px
        "https://shop.test/broken": b"not an image",
        "https://shop.test/html": BytesResult("https://shop.test/html", 200, "text/html", png(900, 900)),
    })
    assert [p.url for p in found] == ["https://shop.test/big"]
    assert (found[0].width, found[0].height) == (1000, 600)
    assert all(cap == 10 * 1024 * 1024 for _, cap in fetch.asked)


def test_blocked_and_failed_downloads_are_skipped():
    page = {"images": ["https://a.test/1", "https://a.test/2", "https://a.test/3"]}
    found, _ = download(page, {
        "https://a.test/1": BlockedURL("private address"),
        "https://a.test/2": FetchError("The file is larger than 10 MB."),
        "https://a.test/3": BytesResult("https://a.test/3", 404, "image/png", b""),
    })
    assert found == []


def test_the_main_photo_is_marked():
    page = {"primary_image": "https://a.test/main", "images": ["https://a.test/other", "https://a.test/main"]}
    found, _ = download(page, {"https://a.test/main": png(700, 700), "https://a.test/other": png(900, 900)})
    assert [(p.url, p.primary) for p in found] == [("https://a.test/main", True), ("https://a.test/other", False)]


# --- choosing --------------------------------------------------------------------


def test_heuristic_prefers_the_main_photo_then_the_largest():
    main = photo("https://a/main", 600, 600, primary=True)
    big = photo("https://a/big", 1600, 1200)
    assert ph.heuristic_pick([big, main]).url == "https://a/main"
    assert ph.heuristic_pick([photo("https://a/s", 600, 600), big]).method == "largest"
    assert ph.heuristic_pick([photo("https://a/s", 600, 600), big]).url == "https://a/big"


def test_one_photo_needs_no_haiku():
    fake = FakeAnthropic()
    chosen = asyncio.run(ph.pick_photo([photo("https://a/1")], Claude(fake), budget_ok=True))
    assert chosen.url == "https://a/1"
    assert fake.requests == []


def test_haiku_picks_with_a_reason_from_thumbnails():
    fake = FakeAnthropic(pick_reply(2, "whole product\non a white background"))
    photos = [photo("https://a/1", primary=True), photo("https://a/2", 2000, 1500)]
    chosen = asyncio.run(ph.pick_photo(photos, Claude(fake), budget_ok=True))
    assert (chosen.url, chosen.method) == ("https://a/2", "haiku")
    assert chosen.reason == "whole product on a white background"
    assert chosen.usage is not None and chosen.usage.cost_usd > 0
    (request,) = fake.requests
    assert request["model"] == "claude-haiku-5-5"
    assert "temperature" not in request
    images = [b for b in request["messages"][0]["content"] if b["type"] == "image"]
    assert len(images) == 2
    for block in images:
        thumb = Image.open(io.BytesIO(base64.b64decode(block["source"]["data"])))
        assert max(thumb.size) <= ph.THUMB_PX


def test_no_budget_means_no_haiku():
    fake = FakeAnthropic()
    photos = [photo("https://a/1"), photo("https://a/2", 2000, 2000)]
    chosen = asyncio.run(ph.pick_photo(photos, Claude(fake), budget_ok=False))
    assert (chosen.url, chosen.method) == ("https://a/2", "largest")
    assert fake.requests == []


@pytest.mark.parametrize("reply", [
    pick_reply(7),  # not one of the photos
    message([{"type": "text", "text": "the second one"}], stop_reason="end_turn"),
    pick_reply(1, stop_reason="refusal"),
])
def test_a_bad_answer_falls_back_to_the_heuristic(reply):
    photos = [photo("https://a/1"), photo("https://a/2", 2000, 2000)]
    chosen = asyncio.run(ph.pick_photo(photos, Claude(FakeAnthropic(reply)), budget_ok=True))
    assert (chosen.url, chosen.method) == ("https://a/2", "largest")
    assert chosen.usage is not None  # the call still cost something


def test_an_api_error_falls_back_to_the_heuristic():
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    photos = [photo("https://a/1", primary=True), photo("https://a/2")]
    chosen = asyncio.run(ph.pick_photo(photos, Claude(FakeAnthropic(error)), budget_ok=True))
    assert chosen.method == "primary"
