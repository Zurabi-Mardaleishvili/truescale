"""parse_structured inside the graph: platform fast paths, regex fallback, the Haiku hook, confidence."""

import asyncio
import json
from dataclasses import replace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.budget.scan import ScanCaps
from app.graph import retry
from app.graph.build import compile_graph
from app.graph.nodes.publish import source_method
from app.graph.nodes.verify import confidence
from app.tools.jsonld import Dimension
from tests.fakes import PRODUCT_URL, FakeWeb, page, product_page
from tests.test_graph import START, drive, scan

SHOPIFY_HEAD = '<script src="https://cdn.shopify.com/s/theme.js"></script>'
API_URL = "https://shop.test/products/wardrobe.json"  # PRODUCT_URL's handle is "wardrobe"
SHOPIFY_PAYLOAD = {
    "product": {
        "title": "Wardrobe W-100", "handle": "wardrobe", "vendor": "Acme",
        "body_html": "<p>Height: 170 cm</p><p>Width: 60 cm</p><p>Depth: 42.5 cm</p>",
        "variants": [{"id": 1, "title": "Default Title", "option1": "Default Title", "sku": "W-100"}],
        "options": [{"name": "Title"}],
    }
}
BOX = {"shape": "box", "length_mm": 600.0, "width_mm": 425.0, "height_mm": 1700.0}


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(retry, "BASE_DELAY_S", 0.0)


def html(body: str = "", head: str = "") -> str:
    return f"<html><head>{head}</head><body>{body}</body></html>"


def evidence(run) -> list[dict]:
    return run.interrupt["evidence"]


# --- platform fast paths ---------------------------------------------------------------


def test_shopify_api_is_read_when_the_page_has_no_embedded_product():
    web = FakeWeb([page(html("<p>A wardrobe</p>", SHOPIFY_HEAD)), page(json.dumps(SHOPIFY_PAYLOAD), url=API_URL)])
    first, _, _ = scan(web)
    assert web.fetched == [PRODUCT_URL, API_URL]
    assert first.interrupt["dims"] == BOX
    assert {c["method"] for c in evidence(first)} == {"shopify"}
    assert first.interrupt["identity"] == {"brand": "Acme", "sku": "W-100"}
    assert first.interrupt["confidence"] == pytest.approx(0.9)
    assert "Shopify store: reading its product API" in first.summaries("tool_call")
    assert "Shopify store: read its product API; 3 dimension values" in first.summaries("tool_result")
    assert first.kinds("parse_structured").count("tool_result") >= 2


def test_embedded_shopify_product_saves_the_request():
    embedded = f'<script type="application/json" data-product-json>{json.dumps(SHOPIFY_PAYLOAD)}</script>'
    web = FakeWeb([page(html(embedded, SHOPIFY_HEAD))])
    first, _, _ = scan(web)
    assert web.fetched == [PRODUCT_URL]
    assert first.interrupt["dims"] == BOX
    assert "Shopify store: read the product data embedded in the page; 3 dimension values" in first.summaries("tool_result")


def test_platform_api_429_is_not_retried_and_json_ld_takes_over():
    shopify_page = product_page(width=60, depth=42.5, height=170).replace("<head>", f"<head>{SHOPIFY_HEAD}")
    web = FakeWeb([page(shopify_page), page("", status=429, url=API_URL)])
    first, _, _ = scan(web)
    assert web.fetched == [PRODUCT_URL, API_URL]
    assert first.summaries("retry") == []
    assert any("answered HTTP 429 (rate limited)" in s for s in first.summaries("warning"))
    assert first.interrupt["dims"] == BOX
    assert {c["method"] for c in evidence(first)} == {"json-ld"}


def test_platform_api_5xx_gets_one_more_try():
    web = FakeWeb([
        page(html("x", SHOPIFY_HEAD)), page("", status=503, url=API_URL), page(json.dumps(SHOPIFY_PAYLOAD), url=API_URL),
    ])
    first, _, _ = scan(web)
    assert web.fetched == [PRODUCT_URL, API_URL, API_URL]
    assert len(first.summaries("retry")) == 1
    assert first.interrupt["dims"] == BOX


def test_platform_api_that_is_not_json():
    web = FakeWeb([page(html("x", SHOPIFY_HEAD)), page("<html>login</html>", url=API_URL)])
    first, _, _ = scan(web)
    assert "The Shopify product API had no product data; using the page itself" in first.summaries("warning")


def test_woocommerce_store_api():
    woo_url = "https://wp.test/product/oak-desk/"
    api = "https://wp.test/wp-json/wc/store/v1/products?slug=oak-desk"
    payload = [{"name": "Oak desk", "slug": "oak-desk", "sku": "WD-1",
                "attributes": [{"name": n, "terms": [{"name": v}]} for n, v in
                               (("Width", "120 cm"), ("Depth", "60 cm"), ("Height", "75 cm"))]}]
    web = FakeWeb([page(html("x", '<link href="/wp-content/plugins/woocommerce/a.css">'), url=woo_url), page(json.dumps(payload), url=api)])
    first, _, _ = scan(web)
    assert web.fetched[1] == api
    assert first.interrupt["dims"] == {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0}
    assert {c["method"] for c in evidence(first)} == {"woocommerce"}


def test_platform_data_wins_and_later_sources_are_not_used():
    embedded = f'<script type="application/json">{json.dumps(SHOPIFY_PAYLOAD)}</script>'
    body = embedded + "<p>Dimensions: 999 x 999 x 999 cm</p>"
    web = FakeWeb([page(product_page(width=70, depth=50, height=180).replace("<body>ok", f"<body>{body}").replace("<head>", f"<head>{SHOPIFY_HEAD}"))])
    first, _, _ = scan(web)
    assert first.interrupt["dims"] == BOX
    assert {c["method"] for c in evidence(first)} == {"shopify"}  # JSON-LD and regex were never needed


# --- regex fallback -----------------------------------------------------------------------


def test_regex_on_page_text_completes_the_box():
    web = FakeWeb([page(html("<h1>Desk</h1><table><tr><th>Dimensions</th><td>120 × 60 × 75 cm</td></tr></table>"))])
    first, second, _ = scan(web, confirm={"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0})
    assert first.interrupt["dims"] == {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0}
    assert first.interrupt["confidence"] == pytest.approx(0.8)
    (chosen,) = {c["evidence"] for c in evidence(first) if c["chosen"]}
    assert chosen == "120 × 60 × 75 cm"
    assert "Found 1 size in the text" in first.summaries("tool_result")
    assert "Read “120 × 60 × 75 cm” as width × depth × height" in first.summaries("decision")
    assert web.published[0]["source_method"] == "regex"
    assert web.llm_calls == []


def test_json_ld_and_regex_combine():
    page_html = product_page(width=60, depth=42.5).replace("<body>ok", "<body><p>Height: 170 cm</p>")
    web = FakeWeb([page(page_html)])
    first, _, _ = scan(web, confirm=BOX)
    assert first.interrupt["dims"] == BOX
    assert first.interrupt["confidence"] == pytest.approx(0.8)  # the weakest source counts
    assert web.published[0]["source_method"] == "json-ld+regex"


def test_packed_size_is_used_with_a_warning_and_lower_confidence():
    web = FakeWeb([page(html("<p>Package dimensions: 65 x 45 x 175 cm</p>"))])
    first, _, _ = scan(web)
    assert first.interrupt["dims"]["height_mm"] == 1750.0
    assert first.interrupt["confidence"] == pytest.approx(0.5)  # 0.80 − 0.30
    assert any(s.startswith("Only a packed size was found") for s in first.summaries("warning"))
    assert "These may be the packed (shipping) size, not the product itself" in first.summaries("warning")
    assert all(c.get("packed") for c in evidence(first))


def test_assembled_size_wins_over_packed():
    text = "<p>Размеры в упаковке: 65x45x175 см</p><p>Размеры без упаковки: 60x42,5x170 см</p>"
    first, _, _ = scan(FakeWeb([page(html(text))]))
    assert first.interrupt["dims"] == BOX
    assert first.interrupt["confidence"] == pytest.approx(0.8)


def test_unlabelled_pair_is_reported_but_not_used():
    web = FakeWeb([page(html("<p>Poster 50 x 70 cm</p>"))])
    first, _, _ = scan(web)
    assert first.interrupt["dims"] is None
    assert "Also saw “50 x 70 cm” without axis labels; not used" in first.summaries("decision")


# --- the Haiku hook ---------------------------------------------------------------------------


def test_haiku_hook_runs_only_when_the_rules_find_nothing():
    web = FakeWeb([page(html("<p>A lovely chair in oak.</p>"))])
    first, _, _ = scan(web)
    assert web.llm_calls == ["A lovely chair in oak."]
    assert "No dimensions in the store's data or the page text" in first.summaries("decision")


def test_haiku_hook_results_are_used():
    web = FakeWeb([page(html("<p>A lovely stool, seventy centimetres tall.</p>"))])
    web.llm_dims = [Dimension("height", 700.0, "llm", "page text", "seventy centimetres tall")]
    first, _, _ = scan(web)
    assert first.interrupt["dims"] == {"height_mm": 700.0}
    assert first.interrupt["evidence"][0]["method"] == "llm"


def test_haiku_hook_is_skipped_when_rules_found_something():
    web = FakeWeb([page(product_page(diameter=20))])
    scan(web)
    assert web.llm_calls == []


def first_run(web: FakeWeb, **start):
    async def main():
        return await drive(compile_graph(InMemorySaver()), {**START, **start}, web)

    return asyncio.run(main())


def test_haiku_usage_goes_into_the_state_and_its_trace_event():
    web = FakeWeb([page(html("<p>A lovely stool, seventy centimetres tall.</p>"))])
    web.llm_dims = [Dimension("height", 700.0, "llm", "page text", "seventy centimetres tall")]
    run = first_run(web)
    assert web.llm_timeouts == [ScanCaps().time_limit_s]
    usage = run.updates["usage"]
    assert (usage["llm_calls"], usage["input_tokens"], usage["output_tokens"]) == (1, 900, 120)
    assert usage["cost_usd"] == pytest.approx(0.00015)
    events = [e for e in run.events if e["node"] == "parse_structured"]
    asking = next(e for e in events if e["kind"] == "tool_call" and "Haiku" in e["summary"])
    assert "input_tokens" not in asking  # the call is reported once, by its result
    (result,) = [e for e in events if e.get("input_tokens") is not None]
    assert result["kind"] == "tool_result"
    assert (result["input_tokens"], result["output_tokens"], result["duration_ms"]) == (900, 120, 800)
    assert result["cost_usd_estimate"] == pytest.approx(0.00015)


def test_haiku_is_skipped_when_the_daily_budget_is_used_up():
    web = FakeWeb([page(html("<p>A lovely chair in oak.</p>"))])
    run = first_run(web, llm_allowed=False)
    assert web.llm_calls == []
    assert "Skipping the AI page reader: today's AI budget is used up" in run.summaries("decision")
    assert "usage" not in run.updates
    assert run.interrupt["dims"] is None


def test_haiku_is_skipped_when_the_scan_has_used_its_time():
    web = FakeWeb([page(html("<p>A lovely chair in oak.</p>"))])
    web.context = lambda: replace(FakeWeb.context(web), caps=ScanCaps(time_limit_s=0))  # type: ignore[method-assign]
    run = first_run(web)
    assert web.llm_calls == []
    assert "Skipping the AI page reader: this scan reached its time limit" in run.summaries("decision")


# --- confidence and source method -------------------------------------------------------------


def candidate(method: str, chosen: bool = True, packed: bool = False) -> dict:
    c = {"axis": "width", "value_mm": 1.0, "method": method, "field": "", "evidence": "", "source_url": "", "chosen": chosen}
    return {**c, "packed": True} if packed else c


def test_confidence_per_source():
    assert confidence([candidate("json-ld")]) == 0.9  # type: ignore[list-item]
    assert confidence([candidate("shopify"), candidate("regex")]) == 0.8  # type: ignore[list-item]
    assert confidence([candidate("llm")]) == 0.7  # type: ignore[list-item]
    assert confidence([candidate("regex", packed=True)]) == 0.5  # type: ignore[list-item]
    assert confidence([candidate("regex", chosen=False), candidate("json-ld")]) == 0.9  # type: ignore[list-item]


def test_source_method_handles_old_candidates_without_flags():
    old = {"axis": "width", "value_mm": 1.0, "method": "json-ld", "field": "", "evidence": "", "source_url": ""}
    assert source_method([old]) == "json-ld"  # type: ignore[list-item]
    assert confidence([old]) == 0.9  # type: ignore[list-item]
