"""fetch_page's browser fallback inside the graph (Chromium faked; real Chromium: test_browser_render.py)."""

import pytest

from app.graph import retry
from app.graph.nodes.fetch import THIN_TEXT_CHARS, thin_reason
from app.safety.ssrf import BlockedURL
from app.tools.browser import RenderError, RenderTimeout
from tests.fakes import PRODUCT_URL, FakeWeb, page, product_page, rendered
from tests.test_graph import scan

SHELL = "<html><head><script src='/app.js'></script></head><body><div id='root'></div></body></html>"
FULL = product_page(width=60, depth=42.5, height=170)  # what the browser sees after JavaScript ran
BOX = {"shape": "box", "length_mm": 600.0, "width_mm": 425.0, "height_mm": 1700.0}
LONG_TEXT = "<html><body>" + "<p>Solid oak, oiled by hand.</p>" * 100 + "</body></html>"


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(retry, "BASE_DELAY_S", 0.0)


def test_thin_reason():
    assert thin_reason(SHELL) == "The page has only 0 characters of text and no JSON-LD"
    assert thin_reason(FULL) is None  # has JSON-LD
    assert thin_reason(LONG_TEXT) is None  # plenty of text
    assert len("Solid oak, oiled by hand.") * 100 > THIN_TEXT_CHARS


def test_thin_page_is_rendered_and_parsed():
    web = FakeWeb([page(SHELL)], renders=[rendered(FULL, expanded=2)])
    first, _, state = scan(web)
    assert web.fetched == [PRODUCT_URL] and web.rendered == [PRODUCT_URL]
    assert first.interrupt is not None and first.interrupt["dims"] == BOX
    assert "The page has only 0 characters of text and no JSON-LD; opening it in a headless browser" in first.summaries("tool_call")
    assert any(s.startswith("Rendered") and "opened 2 tabs" in s for s in first.summaries("tool_result"))
    assert state.values["page"]["rendered"] is True
    assert "html" not in state.values["page"]  # still dropped before the checkpoint


@pytest.mark.parametrize("html", [FULL, LONG_TEXT])
def test_pages_with_json_ld_or_enough_text_are_not_rendered(html):
    web = FakeWeb([page(html)], renders=[rendered(FULL)])
    scan(web)
    assert web.rendered == []


@pytest.mark.parametrize("status", [401, 403])
def test_bot_wall_goes_to_the_browser_without_an_httpx_retry(status):
    web = FakeWeb([page("Access denied", status=status)], renders=[rendered(FULL)])
    first, _, _ = scan(web)
    assert web.fetched == [PRODUCT_URL]  # never retried with httpx (plan 3.7)
    assert web.rendered == [PRODUCT_URL]
    assert first.summaries("retry") == []
    assert first.interrupt is not None and first.interrupt["dims"] == BOX
    assert f"shop.test answered HTTP {status}; opening it in a headless browser" in first.summaries("tool_call")


@pytest.mark.parametrize("status", [404, 429])
def test_404_and_429_are_neither_retried_nor_rendered(status):
    web = FakeWeb([page("nope", status=status)], renders=[rendered(FULL)])
    first, _, _ = scan(web)
    assert web.fetched == [PRODUCT_URL] and web.rendered == []
    assert first.interrupt is not None and first.interrupt["dims"] is None


def test_blocked_url_is_never_rendered():
    web = FakeWeb([BlockedURL("'10.0.0.1' resolves to a non-public address")], renders=[rendered(FULL)])
    scan(web)
    assert web.rendered == []


def test_render_failure_on_a_thin_page_keeps_the_fetched_html():
    web = FakeWeb([page(SHELL)], renders=[RenderError("net::ERR_CONNECTION_RESET")])
    first, _, state = scan(web)
    assert "The browser couldn't load the page (net::ERR_CONNECTION_RESET); using the page as fetched" in first.summaries("warning")
    assert state.values["page"].get("rendered") is None


def test_render_failure_on_403_goes_to_manual_entry():
    web = FakeWeb([page("denied", status=403)], renders=[RenderError("blocked by the SSRF guard")])
    first, _, _ = scan(web)
    assert any(s.startswith("The browser couldn't load the page") and "enter the dimensions" in s
               for s in first.summaries("warning"))
    assert first.interrupt is not None and first.interrupt["missing"] == ["shape"]


def test_render_timeout_gets_one_more_try():
    web = FakeWeb([page("denied", status=403)], renders=[RenderTimeout("the page didn't load in 20 s"), rendered(FULL)])
    first, _, _ = scan(web)
    assert web.rendered == [PRODUCT_URL, PRODUCT_URL]
    assert len(first.summaries("retry")) == 1
    assert first.interrupt is not None and first.interrupt["dims"] == BOX


def test_render_5xx_gets_one_more_try_then_gives_up():
    web = FakeWeb([page(SHELL)], renders=[rendered("err", status=503)])
    first, _, _ = scan(web)
    assert web.rendered == [PRODUCT_URL, PRODUCT_URL]
    assert any("HTTP 503" in s for s in first.summaries("warning"))


def test_browser_also_blocked():
    web = FakeWeb([page("denied", status=403)], renders=[rendered("denied", status=403)])
    first, _, _ = scan(web)
    assert web.rendered == [PRODUCT_URL]  # a 403 in the browser isn't retried either
    assert "In the browser too, the store answered HTTP 403. You can enter the dimensions yourself." in first.summaries("warning")


def test_browser_off():
    web = FakeWeb([page("denied", status=403)])
    first, _, _ = scan(web)
    assert "shop.test answered HTTP 403, and browser rendering is off. You can enter the dimensions yourself." in first.summaries("warning")
    thin = FakeWeb([page(SHELL)])
    first, _, _ = scan(thin)
    assert first.summaries("warning") == []  # the fetched page is simply used
