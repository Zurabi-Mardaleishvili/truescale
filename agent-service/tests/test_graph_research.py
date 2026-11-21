"""research_agent in the graph: routing, skipping, merging its candidates (the agent itself faked)."""

import asyncio
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.budget.scan import empty_usage
from app.graph.build import compile_graph
from app.graph.nodes.research import best_first, merge
from app.llm.claude import SONNET, CallUsage
from app.llm.extract import LlmEvent
from app.llm.research import Research, ResearchCandidate, ResearchReport, ResearchRequest
from tests.fakes import FakeWeb, page, product_page
from tests.test_graph import START, Run, drive, scan

SPEC_URL = "https://maker.test/w-100/specs.pdf"  # names the page's model (product_page: mpn W-100)
TURN = CallUsage(SONNET, input_tokens=12_000, output_tokens=800, web_search_requests=1, cost_usd=0.042, duration_ms=9_000)


def found(shape: str = "box", packed: bool = False, method: str = "manufacturer_document", match: str = "exact",
          **dims_mm: float) -> ResearchCandidate:
    return ResearchCandidate.model_validate({
        "shape": shape, "match": match, "dims": [{"axis": a, "value_mm": v} for a, v in dims_mm.items()],
        "unit": "mm", "packed": packed, "source_url": SPEC_URL, "method": method,
        "evidence": " x ".join(f"{v:g}" for v in dims_mm.values()) + " mm",
    })


def answer(*candidates: ResearchCandidate, summary: str = "Found in the spec sheet"):
    def result(request: ResearchRequest) -> Research:
        usage = {**request.usage, "llm_calls": request.usage["llm_calls"] + 1, "cost_usd": 0.042, "tool_calls": 1, "web_searches": 1}
        report = ResearchReport(candidates=list(candidates), summary=summary)
        return Research(usage=usage, outcome="found" if candidates else "none", report=report, calls=[TURN], reason=summary)  # type: ignore[arg-type]

    return result


def first_run(web: FakeWeb, **start: Any) -> Run:
    return asyncio.run(drive(compile_graph(InMemorySaver()), {**START, **start}, web))


def nothing_on_the_page() -> FakeWeb:
    """A product page (Acme W-100 in JSON-LD) that gives no size."""
    return FakeWeb([page(product_page())])


def test_no_dims_research_fills_the_box_and_the_verifier_scores_it():
    web = nothing_on_the_page()
    web.research_result = answer(found(width=1200, depth=600, height=750))
    web.research_events = [LlmEvent("tool_call", "Searching the web: “Acme D-1 dimensions”"), LlmEvent("tool_result", "turn 1", TURN)]
    first, _, state = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0}
    assert first.interrupt["missing"] == []
    assert first.interrupt["confidence"] == pytest.approx(0.75)  # plan 3.5: manufacturer document naming the model
    assert first.interrupt["confidence_level"] == "medium"
    evidence = first.interrupt["evidence"]
    assert all(c["method"] == "research" and c["chosen"] and c["source_url"] == SPEC_URL for c in evidence)
    assert evidence[0]["field"] == "manufacturer document" and evidence[0]["unit"] == "mm"
    assert state.values["research_rounds"] == 1 and state.values["usage"]["web_searches"] == 1


def test_research_events_are_streamed_with_the_calls_metrics():
    web = nothing_on_the_page()
    web.research_result = answer(found(width=1200, depth=600, height=750))
    web.research_events = [LlmEvent("tool_call", "Searching the web: “Acme D-1 dimensions”"), LlmEvent("tool_result", "turn 1", TURN)]
    first, _, _ = scan(web)
    kinds = first.kinds("research_agent")
    assert kinds[0] == "node_start" and kinds[-1] == "node_end"
    events = [e for e in first.events if e["node"] == "research_agent"]
    assert events[1]["summary"] == "Searching the web: “Acme D-1 dimensions”"
    turn = next(e for e in events if e["summary"] == "turn 1")
    assert turn["input_tokens"] == 12_000 and turn["cost_usd_estimate"] == pytest.approx(0.042)
    assert "Research agent: Found in the spec sheet" in first.summaries("decision")
    assert "Research found 1200 × 600 × 750 mm (box) (from manufacturer document)" in first.summaries("decision")


def test_partial_page_dims_keep_the_page_value_and_fill_the_gap():
    web = FakeWeb([page(product_page(diameter=20))])  # a pot: diameter 200 mm, no height
    web.research_result = answer(found("cylinder", diameter=210, height=110))
    first, _, _ = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "cylinder", "diameter_mm": 200.0, "height_mm": 110.0}
    request = web.research_requests[0]
    assert request.found == "Found diameter 200 mm (cylinder); missing height"
    by_axis = {(c["method"], c["axis"]): c["chosen"] for c in first.interrupt["evidence"]}
    assert by_axis[("json-ld", "diameter")] is True
    assert by_axis[("research", "diameter")] is False and by_axis[("research", "height")] is True


def test_request_carries_identity_usage_and_caps():
    web = FakeWeb([page(product_page(diameter=20))])
    web.research_result = answer()
    scan(web)
    request = web.research_requests[0]
    assert request.identity["brand"] == "Acme" and request.identity["mpn"] == "W-100"
    assert request.name == "Wardrobe W-100" and request.round == 1 and request.feedback is None
    assert request.render is None  # browser off in this context


def test_no_candidates_go_to_manual_entry():
    web = nothing_on_the_page()
    web.research_result = answer(summary="No source names this model.")
    first, _, state = scan(web)
    assert first.interrupt is not None and first.interrupt["dims"] is None
    assert "No size from the web; asking you to enter the dimensions" in first.summaries("decision")
    assert "Research agent: No source names this model." in first.summaries("decision")
    # Haiku on the page, then one research round: "nothing found" isn't sent back to research
    assert state.values["usage"]["llm_calls"] == 2
    assert [r.round for r in web.research_requests] == [1] and web.research_requests[0].feedback is None
    assert any(s.startswith("Not passed: No dimensions found yet") for s in first.summaries("decision"))


def test_no_research_when_the_daily_budget_is_used_up():
    web = nothing_on_the_page()
    web.research_result = answer(found(width=1, depth=1, height=1))
    run = first_run(web, llm_allowed=False)
    assert web.research_requests == []
    assert "Skipping web research: today's AI budget is used up" in run.summaries("decision")


def test_no_research_when_a_scan_cap_is_reached():
    web = nothing_on_the_page()
    web.research_result = answer(found(width=1, depth=1, height=1))
    run = first_run(web, usage={**empty_usage(), "llm_ms": 60_000})
    assert web.research_requests == []
    assert "Skipping web research: this scan reached its time limit" in run.summaries("decision")


# --- merging (pure) -----------------------------------------------------------------------------


def test_best_first_prefers_product_sizes_then_manufacturer_sources():
    retailer = found(method="retailer_page", width=1, depth=1, height=1)
    packed_doc = found(method="manufacturer_document", packed=True, width=2, depth=2, height=2)
    maker = found(method="manufacturer_page", width=3, depth=3, height=3)
    assert best_first([retailer, packed_doc, maker]) == [maker, retailer, packed_doc]


def test_merge_with_nothing_on_the_page():
    candidates, dims, missing = merge([], [found(width=1200, depth=600, height=750)])
    assert dims == {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0} and missing == []
    assert [c["chosen"] for c in candidates] == [True, True, True]


def test_merge_takes_each_axis_from_the_best_source_only():
    retailer = found(method="retailer_page", width=1000, depth=500, height=700)
    maker = found(method="manufacturer_document", width=1200, depth=600, height=750)
    candidates, dims, _ = merge([], [retailer, maker])
    assert dims == {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0}
    assert [c["chosen"] for c in candidates] == [True, True, True, False, False, False]


def test_merge_does_not_choose_a_side_the_fit_box_ignores():
    page = [{"axis": "diameter", "value_mm": 200.0, "method": "json-ld", "field": "", "evidence": "", "source_url": "u", "chosen": True}]
    candidates, dims, missing = merge(page, [found(width=300, depth=300, height=110)])  # type: ignore[list-item]
    assert dims == {"shape": "cylinder", "diameter_mm": 200.0, "height_mm": 110.0} and missing == []
    chosen = {c["axis"]: c["chosen"] for c in candidates if c["method"] == "research"}
    assert chosen == {"width": False, "depth": False, "height": True}


def test_merge_marks_packed_sizes():
    candidates, _, _ = merge([], [found(packed=True, width=1270, depth=1270, height=270)])
    assert all(c.get("packed") for c in candidates)


def test_research_that_only_repeats_the_page_says_so():
    web = FakeWeb([page(product_page(diameter=20))])
    web.research_result = answer(found("cylinder", method="store_page", diameter=200))
    first, _, _ = scan(web)
    assert first.interrupt is not None and first.interrupt["missing"] == ["height_mm"]
    assert "Nothing new from the web (only values the page already gave); asking you to fill in the rest" in first.summaries("decision")


# --- match levels ---------------------------------------------------------------------------------


def test_uncertain_matches_are_shown_but_never_used():
    web = nothing_on_the_page()
    web.research_result = answer(found(match="uncertain", width=1700, depth=1350, height=725))
    first, _, _ = scan(web)
    assert first.interrupt is not None and first.interrupt["dims"] is None
    assert first.interrupt["confidence"] is None
    evidence = first.interrupt["evidence"]
    assert len(evidence) == 3 and all(c["match"] == "uncertain" and not c["chosen"] for c in evidence)
    assert all(c["to_check"] for c in evidence)  # the confirm form offers them
    assert ("Possible match only (width 1700 mm, depth 1350 mm, height 725 mm, manufacturer document on maker.test): "
            "not used; shown on the confirm form for you to check") in first.summaries("warning")
    assert "Only uncertain matches on the web; asking you to check them and enter the dimensions" in first.summaries("decision")


def test_an_exact_match_wins_over_an_uncertain_one():
    web = nothing_on_the_page()
    web.research_result = answer(found(match="uncertain", width=1700, depth=1350, height=725),
                                 found(match="likely", method="retailer_page", width=1200, depth=600, height=750))
    first, _, _ = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0}
    chosen = {(c["match"], c["chosen"]) for c in first.interrupt["evidence"]}
    assert chosen == {("likely", True), ("uncertain", False)}


def test_best_first_ranks_exact_before_likely_before_uncertain():
    uncertain = found(match="uncertain", method="manufacturer_document", width=1, depth=1, height=1)
    likely = found(match="likely", method="manufacturer_document", width=2, depth=2, height=2)
    exact_retailer = found(match="exact", method="retailer_page", width=3, depth=3, height=3)
    assert best_first([uncertain, likely, exact_retailer]) == [exact_retailer, likely, uncertain]


def test_cost_cap_skips_research_with_its_message():
    web = nothing_on_the_page()
    web.research_result = answer(found(width=1, depth=1, height=1))
    run = first_run(web, usage={**empty_usage(), "cost_usd": 0.12})
    assert web.research_requests == [] and web.llm_calls == []
    assert run.summaries("decision").count("Stopped: this scan's cost limit was reached") == 2  # Haiku step, then research
