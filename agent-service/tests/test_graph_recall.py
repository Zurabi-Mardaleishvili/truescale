"""Confirmed results in the graph: by canonical URL (graph input from POST /scans) and by identifier (recall node)."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.graph.build import compile_graph
from app.graph.routing import route_after_parse, route_after_recall, route_start
from app.rag.confirmations import PastConfirmation, url_recall_input
from tests.fakes import PRODUCT_URL, FakeWeb, page, product_page
from tests.test_graph import BOX, CONFIG, START, Run, drive

WHEN = datetime(2026, 11, 20, tzinfo=UTC)
OTHER_STORE = "https://other.test/p/acme-wardrobe"


def past(dims: dict[str, Any] = BOX, identifier: str | None = "W-100", url: str = OTHER_STORE) -> PastConfirmation:
    return PastConfirmation(3, WHEN, url, identifier, "Acme wardrobe", "wardrobe", dims, "json-ld", url)  # type: ignore[arg-type]


def run(web: FakeWeb, start: dict[str, Any], confirm: dict[str, Any] | None = None) -> tuple[Run, Run | None, Any]:
    async def main():
        graph = compile_graph(InMemorySaver())
        first = await drive(graph, start, web)
        second = await drive(graph, Command(resume=confirm), web) if confirm else None
        return first, second, (await graph.aget_state(CONFIG)).values

    return asyncio.run(main())


def nodes(r: Run) -> list[str]:
    return [e["node"] for e in r.events if e["kind"] == "node_start"]


def test_routes():
    assert route_start({"recalled": {"match": "url"}}) == "human_confirm"  # type: ignore[typeddict-item]
    assert route_start({}) == "fetch_page"
    with_id = {"use_past": True, "identity": {"mpn": "W-100"}, "dims": BOX, "missing": []}
    assert route_after_parse(with_id) == "recall"  # type: ignore[arg-type]
    assert route_after_parse({**with_id, "use_past": False}) == "verifier"  # type: ignore[arg-type]
    assert route_after_parse({**with_id, "identity": {"sku": "123456"}}) == "verifier"  # type: ignore[arg-type]
    assert route_after_recall({**with_id, "recalled": {"match": "identifier"}}) == "human_confirm"  # type: ignore[arg-type]
    assert route_after_recall({**with_id, "dims": None, "missing": ["shape"]}) == "research_agent"  # type: ignore[arg-type]


# --- by identifier --------------------------------------------------------------------------------------


def test_same_identifier_goes_straight_to_confirm_with_the_confirmed_size():
    web = FakeWeb()
    web.past = [past()]
    first, _, state = run(web, {**START, "use_past": True})
    assert web.lookups == [["W-100"]]
    assert nodes(first) == ["fetch_page", "parse_structured", "recall"]  # no verifier, no research
    assert "Found a confirmed result from 20 November 2026 (the same model number, W-100): 600 × 425 × 1700 mm (box)" \
        in first.summaries("decision")
    assert first.interrupt is not None
    assert first.interrupt["dims"] == BOX and first.interrupt["confidence"] == pytest.approx(0.95)
    assert first.interrupt["confidence_level"] == "high"
    assert first.interrupt["recalled"] == {"confirmed_at": WHEN.isoformat(), "match": "identifier"}
    assert first.interrupt["evidence"][0]["method"] == "confirmation"
    assert any(c["method"] == "json-ld" and not c["chosen"] for c in first.interrupt["evidence"])
    assert first.interrupt["images"] == ["https://shop.test/img/w100.jpg"]  # the page was read
    assert state["source_texts"] == {} and "html" not in state["page"]  # nothing big in the checkpoint


def test_a_page_size_that_disagrees_is_a_warning():
    web = FakeWeb([page(product_page(width=60, depth=42.5, height=200))])
    web.past = [past()]
    first, _, _ = run(web, {**START, "use_past": True})
    assert any(s.startswith("The page itself gives 600 × 425 × 2000 mm (box)") for s in first.summaries("warning"))
    assert first.interrupt is not None and first.interrupt["dims"] == BOX
    assert first.interrupt["confidence"] == pytest.approx(0.65)


def test_no_confirmed_result_measures_as_usual():
    web = FakeWeb()
    web.past = [past(identifier="Z-999")]
    first, _, state = run(web, {**START, "use_past": True})
    assert "No confirmed result for W-100 yet" in first.summaries("decision")
    assert nodes(first) == ["fetch_page", "parse_structured", "recall", "verifier"]
    assert first.interrupt is not None and first.interrupt["recalled"] is None
    assert first.interrupt["confidence"] == pytest.approx(0.9)
    assert not state.get("recalled")


def test_rescan_skips_the_lookup():
    web = FakeWeb()
    web.past = [past()]
    first, _, _ = run(web, {**START, "use_past": False})
    assert web.lookups == []
    assert "recall" not in nodes(first)
    assert first.interrupt is not None and first.interrupt["recalled"] is None


def test_a_failed_lookup_measures_as_usual():
    web = FakeWeb()
    web.past = []

    async def broken(identifiers):
        raise OSError("database unreachable")

    web.find_confirmation = broken  # type: ignore[method-assign]
    first, _, _ = run(web, {**START, "use_past": True})
    assert "Couldn't check for confirmed results; measuring as usual" in first.summaries("warning")
    assert first.interrupt is not None and first.interrupt["confidence"] == pytest.approx(0.9)


def test_confirming_a_recalled_size_keeps_its_source():
    web = FakeWeb()
    web.past = [past()]
    _, _, _ = run(web, {**START, "use_past": True}, confirm=BOX)
    (published,) = web.published
    assert published["source_method"] == "json-ld" and published["source_url"] == OTHER_STORE
    assert published["identifier"] == "W-100" and published["category_id"] == "wardrobe"


# --- by canonical URL (POST /scans found it before the graph) --------------------------------------------


def test_a_url_match_starts_at_confirm_without_fetching():
    web = FakeWeb()
    recalled = past(url=START["canonical_url"], identifier=None)
    first, _, _ = run(web, {**START, "use_past": True, **url_recall_input(recalled, PRODUCT_URL)})
    assert web.fetched == []
    assert nodes(first) == []  # straight to the interrupt
    assert first.interrupt is not None
    assert first.interrupt["dims"] == BOX and first.interrupt["confidence"] == pytest.approx(0.95)
    assert first.interrupt["name"] == "Acme wardrobe"
    assert first.interrupt["recalled"] == {"confirmed_at": WHEN.isoformat(), "match": "url"}


def test_a_url_match_corrected_by_the_user_counts_as_the_users():
    web = FakeWeb()
    recalled = past(url=START["canonical_url"])
    corrected = {**BOX, "height_mm": 1750.0}
    _, second, _ = run(web, {**START, **url_recall_input(recalled, PRODUCT_URL)}, confirm=corrected)
    assert second is not None and nodes(second) == ["build_fitbox", "publish"]
    (published,) = web.published
    assert published["source_method"] == "user" and published["confirmed"] == corrected
    assert published["identifier"] == "W-100"  # kept from the recalled row: the page wasn't read
    assert published["title"] == "Acme wardrobe"
