import asyncio

from app.tools.browser import RenderError
from app.tools.render_tool import MAX_TEXT_CHARS, RENDER_PAGE_TOOL, RenderPageTool
from tests.fakes import rendered

SCAN_URL = "https://isurve.ge/products/%E1%83%94%E1%83%9B-arshia?utm_source=fb"
FINAL_URL = "https://isurve.ge/collections/pots/products/%E1%83%94%E1%83%9B-arshia"


def run(coro):
    return asyncio.run(coro)


def tool(render_results=None) -> tuple[RenderPageTool, list[str]]:
    seen: list[str] = []
    results = list(render_results or [rendered("<html></html>")])

    async def render(url):
        seen.append(url)
        result = results.pop(0) if len(results) > 1 else results[0]
        if isinstance(result, Exception):
            raise result
        return result

    return RenderPageTool.for_scan([SCAN_URL, FINAL_URL, None], render), seen


def test_schema():
    assert RENDER_PAGE_TOOL["name"] == "render_page"
    assert RENDER_PAGE_TOOL["parameters"]["required"] == ["url"]
    assert RENDER_PAGE_TOOL["type"] == "function" and RENDER_PAGE_TOOL["strict"] is True


def test_only_the_scans_own_page():
    t, seen = tool()
    assert t.allows(SCAN_URL)
    assert t.allows("https://ISURVE.GE/products/ემ-arshia#reviews")  # decoded, other case, fragment
    assert t.allows(FINAL_URL)
    for other in ("https://isurve.ge/products/other", "http://127.0.0.1:8765/health", "https://evil.test/?u=" + SCAN_URL):
        out = run(t(other))
        assert out.is_error and "only opens the product page" in out.content
    assert seen == []


def test_renders_and_formats_text():
    page = rendered("<html></html>", expanded=2)
    page = type(page)(**{**page.__dict__, "text": "Width: 120 cm"})
    t, seen = tool([page])
    out = run(t(SCAN_URL))
    assert not out.is_error
    assert "Tabs opened: 2" in out.content and out.content.endswith("Width: 120 cm")
    assert seen == [SCAN_URL]


def test_long_text_is_trimmed():
    page = rendered("<html></html>")
    page = type(page)(**{**page.__dict__, "text": "x" * (MAX_TEXT_CHARS + 50)})
    out = run(tool([page])[0](SCAN_URL))
    assert out.content.endswith(f"[trimmed to the first {MAX_TEXT_CHARS} characters]")


def test_calls_are_capped_per_scan():
    t, seen = tool()
    run(t(SCAN_URL))
    run(t(FINAL_URL))
    out = run(t(SCAN_URL))
    assert out.is_error and "already used 2 times" in out.content
    assert len(seen) == 2


def test_browser_errors_and_browser_off():
    out = run(tool([RenderError("blocked by the SSRF guard")])[0](SCAN_URL))
    assert out.is_error and "blocked by the SSRF guard" in out.content
    off = RenderPageTool.for_scan([SCAN_URL], None)
    assert run(off(SCAN_URL)).is_error
