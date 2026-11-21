"""The scan graph end to end on an in-memory checkpointer, with the network faked."""

import asyncio
import gzip
import json
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.graph import retry
from app.graph.build import RUN_OPTIONS, compile_graph
from app.graph.nodes.fetch import size_text
from app.graph.routing import route_after_parse
from app.observability.trace import trace_from_custom
from app.safety.ssrf import BlockedURL
from app.storage.supabase import StorageError
from app.tools.safe_fetch import FetchError, FetchTimeout
from tests.fakes import PRODUCT_URL, FakeWeb, page, product_page

FIXTURES = Path(__file__).resolve().parents[2] / "eval" / "fixtures"
START = {"scan_id": "s1", "url": PRODUCT_URL, "canonical_url": "https://shop.test/products/wardrobe", "research_rounds": 0}
BOX = {"shape": "box", "length_mm": 600.0, "width_mm": 425.0, "height_mm": 1700.0}
CONFIG = {"configurable": {"thread_id": "s1"}}


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(retry, "BASE_DELAY_S", 0.0)


class Run:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.interrupt: dict[str, Any] | None = None
        self.updates: dict[str, Any] = {}

    def kinds(self, node: str) -> list[str]:
        return [e["kind"] for e in self.events if e["node"] == node]

    def summaries(self, kind: str) -> list[str]:
        return [e["summary"] for e in self.events if e["kind"] == kind]


async def drive(graph, graph_input, web: FakeWeb) -> Run:
    run = Run()
    async for part in graph.astream(graph_input, CONFIG, context=web.context(), **RUN_OPTIONS):
        if part["type"] == "custom" and (trace := trace_from_custom(part["data"])):
            run.events.append(dict(trace))
        elif part["type"] == "updates":
            for node, update in part["data"].items():
                if node == "__interrupt__":
                    run.interrupt = update[0].value
                else:
                    run.updates.update(update or {})
    return run


def scan(web: FakeWeb, confirm: dict[str, Any] | None = None) -> tuple[Run, Run | None, Any]:
    """Run to the interrupt, optionally resume with `confirm`; return both runs and the final state."""

    async def main():
        graph = compile_graph(InMemorySaver())
        first = await drive(graph, START, web)
        second = await drive(graph, Command(resume=confirm), web) if confirm else None
        return first, second, await graph.aget_state(CONFIG)

    return asyncio.run(main())


# --- routing -------------------------------------------------------------------


def test_route_after_parse():
    assert route_after_parse({"dims": BOX, "missing": []}) == "verifier"  # type: ignore[typeddict-item]
    partial = {"shape": "cylinder", "diameter_mm": 200.0}
    assert route_after_parse({"dims": partial, "missing": ["height_mm"]}) == "research_agent"  # type: ignore[typeddict-item]
    assert route_after_parse({"dims": None, "missing": ["shape"]}) == "research_agent"
    assert route_after_parse({}) == "research_agent"


def test_size_text():
    assert size_text(513) == "513 bytes"
    assert size_text(250_000) == "244 KB"


# --- the happy path ----------------------------------------------------------


def test_json_ld_dims_go_through_verifier_and_pause():
    web = FakeWeb()
    first, _, state = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == BOX
    assert first.interrupt["missing"] == []
    assert first.interrupt["confidence"] == pytest.approx(0.9)
    assert {c["axis"] for c in first.interrupt["evidence"]} == {"width", "depth", "height"}
    assert first.interrupt["images"] == ["https://shop.test/img/w100.jpg"]
    assert first.interrupt["identity"] == {"brand": "Acme", "mpn": "W-100"}
    assert first.interrupt["name"] == "Wardrobe W-100"
    assert first.kinds("verifier") == ["node_start", "decision", "decision", "node_end"]  # no norms yet; passed
    assert state.next == ("human_confirm",)
    assert web.fetched == [PRODUCT_URL]


def test_page_html_never_reaches_the_checkpoint():
    _, _, state = scan(FakeWeb())
    assert "html" not in state.values["page"]
    assert state.values["page"]["name"] == "Wardrobe W-100"


def test_nothing_is_emitted_from_human_confirm_before_the_pause():
    first, _, _ = scan(FakeWeb())
    assert first.kinds("human_confirm") == []


def test_confirm_builds_and_publishes():
    web = FakeWeb()
    _, second, state = scan(web, confirm=BOX)
    assert second is not None
    assert second.updates["fitbox_url"] == "https://storage.test/fitboxes/s1.glb"
    (path, glb), = web.uploads
    assert path == "s1.glb" and glb[:4] == b"glTF"
    (published,) = web.published
    assert published["source_method"] == "json-ld"
    assert published["source_url"] == PRODUCT_URL
    assert published["identifier"] == "W-100"
    assert published["confirmed"] == BOX
    assert second.summaries("decision")[0] == "You confirmed 600 × 425 × 1700 mm (box)"
    assert [e["node"] for e in second.events if e["kind"] == "node_start"] == ["build_fitbox", "publish"]
    assert state.next == ()
    assert state.values["fitbox_glb"] is None  # the GLB isn't kept in the checkpoint


def test_corrected_dims_count_as_the_users():
    web = FakeWeb()
    corrected = {**BOX, "height_mm": 1800.0}
    _, second, _ = scan(web, confirm=corrected)
    assert web.published[0]["source_method"] == "user"
    assert web.published[0]["source_url"] is None
    assert second is not None and second.summaries("decision")[0].startswith("You entered")


def test_every_node_reports_start_and_end():
    first, second, _ = scan(FakeWeb(), confirm=BOX)
    assert second is not None
    for run, nodes in ((first, ["fetch_page", "parse_structured", "verifier"]), (second, ["build_fitbox", "publish"])):
        for node in nodes:
            kinds = run.kinds(node)
            assert kinds[0] == "node_start" and kinds[-1] == "node_end", node
            end = next(e for e in run.events if e["node"] == node and e["kind"] == "node_end")
            assert end["duration_ms"] >= 0


# --- no or partial dims: research (none here), then manual entry -------------


def test_partial_dims_pause_with_what_was_found_and_what_is_missing():
    web = FakeWeb([page(product_page(diameter=20))])  # a pot: diameter but no height
    first, _, _ = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "cylinder", "diameter_mm": 200.0}
    assert first.interrupt["missing"] == ["height_mm"]
    assert first.interrupt["confidence"] is None
    assert first.interrupt["evidence"][0]["axis"] == "diameter"
    assert "Found diameter 200 mm (cylinder); missing height; asking you to fill in the rest" in first.summaries("decision")
    assert "Web research is switched off; asking you for the missing dimensions" in first.summaries("decision")
    assert "Not passed: Still missing: height. You'll check and fill in the dimensions." in first.summaries("decision")


def test_evidence_cites_the_page_without_tracking_parameters():
    first, _, _ = scan(FakeWeb())
    assert first.interrupt is not None
    assert {c["source_url"] for c in first.interrupt["evidence"]} == {"https://shop.test/products/wardrobe"}


def test_completing_partial_dims_publishes_as_the_users():
    web = FakeWeb([page(product_page(diameter=20))])
    scan(web, confirm={"shape": "cylinder", "diameter_mm": 200.0, "height_mm": 110.0})
    assert web.published[0]["confirmed"]["height_mm"] == 110.0
    assert web.published[0]["source_method"] == "user"


def test_page_without_structured_data():
    web = FakeWeb([page("<html><body>No data here</body></html>")])
    first, second, _ = scan(web, confirm={"shape": "cylinder", "diameter_mm": 200.0, "height_mm": 120.0})
    assert first.interrupt is not None and first.interrupt["dims"] is None
    assert first.interrupt["missing"] == ["shape"]
    assert "No structured product data on the page" in first.summaries("tool_result")
    assert web.published[0]["source_method"] == "user"
    assert second is not None and second.updates["fitbox_url"].endswith("/s1.glb")


@pytest.mark.parametrize("status", [403, 404])
def test_403_and_404_are_not_retried(status):
    web = FakeWeb([page("blocked", status=status)])
    first, _, _ = scan(web)
    assert len(web.fetched) == 1
    assert first.interrupt is not None and first.interrupt["dims"] is None
    assert any(f"HTTP {status}" in s for s in first.summaries("warning"))
    assert first.summaries("retry") == []


def test_503_is_retried_then_succeeds():
    web = FakeWeb([page("busy", status=503), page(product_page(width=60, depth=42.5, height=170))])
    first, _, _ = scan(web)
    assert len(web.fetched) == 2
    assert first.summaries("retry") == ["Attempt 1 failed (HTTP 503); retrying"]
    assert first.interrupt is not None and first.interrupt["dims"] == BOX


def test_429_is_never_retried_on_store_fetches():
    web = FakeWeb([page("slow down", status=429)])
    first, _, _ = scan(web)
    assert len(web.fetched) == 1
    assert first.summaries("retry") == []
    assert "shop.test answered HTTP 429 (rate limited). You can enter the dimensions yourself." in first.summaries("warning")
    assert first.interrupt is not None and first.interrupt["dims"] is None


def test_5xx_gives_up_after_two_attempts():
    web = FakeWeb([page("down", status=502)])
    first, _, _ = scan(web)
    assert len(web.fetched) == 2
    assert len(first.summaries("retry")) == 1
    assert any("HTTP 502" in s for s in first.summaries("warning"))
    assert first.interrupt is not None and first.interrupt["dims"] is None


def test_timeouts_get_two_attempts():
    web = FakeWeb([FetchTimeout("slow")])
    first, _, _ = scan(web)
    assert len(web.fetched) == 2
    assert first.interrupt is not None and first.interrupt["dims"] is None


def test_timeout_then_success():
    web = FakeWeb([FetchTimeout("slow"), page(product_page(width=60, depth=42.5, height=170))])
    first, _, _ = scan(web)
    assert len(web.fetched) == 2
    assert first.interrupt is not None and first.interrupt["dims"] == BOX


@pytest.mark.parametrize("error", [FetchError("too large"), BlockedURL("internal address")])
def test_unfetchable_pages_fall_back_to_manual_entry_without_retry(error):
    web = FakeWeb([error])
    first, _, _ = scan(web)
    assert len(web.fetched) == 1
    assert first.interrupt is not None and first.interrupt["dims"] is None
    assert any(str(error) in s for s in first.summaries("warning"))


# --- publish -----------------------------------------------------------------


def test_storage_5xx_is_retried():
    web = FakeWeb(upload_errors=[StorageError("HTTP 503", status=503)])
    _, second, _ = scan(web, confirm=BOX)
    assert len(web.uploads) == 2
    assert second is not None and second.summaries("retry") == ["Attempt 1 failed (HTTP 503); retrying"]


def test_storage_4xx_fails_the_run():
    web = FakeWeb(upload_errors=[StorageError("HTTP 400: bad", status=400)])
    with pytest.raises(StorageError):
        scan(web, confirm=BOX)
    assert len(web.uploads) == 1
    assert web.published == []


# --- a real store page -------------------------------------------------------


def fixture_page(name: str):
    meta = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    html = gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")
    return page(html, url=meta["final_url"])


@pytest.mark.skipif(not (FIXTURES / "isurve_wardrobe_is0012.html.gz").exists(), reason="fixture missing")
def test_wardrobe_fixture_becomes_a_box():
    web = FakeWeb([fixture_page("isurve_wardrobe_is0012")])
    first, _, _ = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "box", "length_mm": 600.0, "width_mm": 425.0, "height_mm": 1700.0}


@pytest.mark.skipif(not (FIXTURES / "isurve_enamel_pot_arshia.html.gz").exists(), reason="fixture missing")
def test_pot_fixture_pauses_with_its_diameter_and_missing_height():
    web = FakeWeb([fixture_page("isurve_enamel_pot_arshia")])
    first, _, _ = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "cylinder", "diameter_mm": 200.0}
    assert first.interrupt["missing"] == ["height_mm"]
    assert first.interrupt["identity"] == {"brand": "ARSHIA", "model": "287674008", "sku": "26568"}
    assert len(web.fetched) == 1  # Shopify data embedded in the page: no API request


@pytest.mark.skipif(not (FIXTURES / "isurve_minifridge_midea.html.gz").exists(), reason="fixture missing")
def test_minifridge_fixture_reads_the_combined_size_line():
    """'ზომები (სიგანეxსიღრმეxსიმაღლე): 440*430*850 მმ': the regex step, with the page's axis order."""
    web = FakeWeb([fixture_page("isurve_minifridge_midea")])
    first, _, _ = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "box", "length_mm": 440.0, "width_mm": 430.0, "height_mm": 850.0}
    assert first.interrupt["confidence"] == pytest.approx(0.8)  # plan 3.5: page text, regex match
    chosen = [c for c in first.interrupt["evidence"] if c.get("chosen")]
    assert {c["method"] for c in chosen} == {"regex"}
    assert chosen[0]["evidence"] == "440*430*850 მმ"
    assert first.interrupt["identity"]["model"] == "MERD86FGG01"
    assert len(web.fetched) == 1
