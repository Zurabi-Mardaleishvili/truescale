"""The verifier in the graph: feedback loops to research, the judge, norms, and what reaches the checkpoint."""

import asyncio
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.budget.scan import empty_usage
from app.graph.build import compile_graph
from app.graph.routing import route_after_verify
from app.llm.claude import HAIKU, SONNET, CallUsage
from app.llm.research import Research, ResearchReport, ResearchRequest
from app.verify.judge import Verdict
from app.verify.rules import CategoryNorm
from tests.fakes import CLASSIFY_USAGE, FakeNorms, FakeWeb, page, product_page
from tests.test_graph import CONFIG, START, Run, drive
from tests.test_graph_research import SPEC_URL, found

OTHER_URL = "https://other.test/desks/oak-desk"  # names no model
JUDGE_USAGE = CallUsage(SONNET, input_tokens=1500, output_tokens=60, cost_usd=0.0036, duration_ms=1200)
BOX = {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0}


def research_answer(*candidates, texts: dict[str, str] | None = None):
    def result(request: ResearchRequest) -> Research:
        usage = {**request.usage, "llm_calls": request.usage["llm_calls"] + 1, "cost_usd": request.usage["cost_usd"] + 0.03}
        report = ResearchReport(candidates=list(candidates), summary="found")
        return Research(usage=usage, outcome="found" if candidates else "none", report=report, reason="found",  # type: ignore[arg-type]
                        texts=dict(texts or {}))
    return result


def at(url: str, **kw: Any):
    c = found(**kw)
    return c.model_copy(update={"source_url": url})


def run(web: FakeWeb, **start: Any) -> tuple[Run, dict[str, Any]]:
    async def main():
        graph = compile_graph(InMemorySaver())
        first = await drive(graph, {**START, **start}, web)
        return first, (await graph.aget_state(CONFIG)).values

    return asyncio.run(main())


def packed_page() -> FakeWeb:
    """The page gives only a packed size; research can find the assembled one."""
    html = product_page().replace("<body>ok</body>", "<body><p>Package dimensions: 65 x 45 x 175 cm</p></body>")
    return FakeWeb([page(html)])


def test_route_after_verify():
    assert route_after_verify({"retry_research": True}) == "research_agent"  # type: ignore[typeddict-item]
    assert route_after_verify({"retry_research": False}) == "human_confirm"  # type: ignore[typeddict-item]
    assert route_after_verify({}) == "human_confirm"


def test_packed_page_size_goes_back_to_research_which_finds_the_assembled_size():
    web = packed_page()
    web.research_result = research_answer(found(width=1200, depth=600, height=750))
    first, state = run(web)
    assert first.interrupt is not None and first.interrupt["dims"] == BOX
    assert first.interrupt["confidence"] == pytest.approx(0.75) and first.interrupt["confidence_level"] == "medium"
    request = web.research_requests[0]
    assert request.round == 1 and request.feedback is not None and "it looks like the packed size" in request.feedback
    rejected = [c for c in first.interrupt["evidence"] if c.get("rejected")]
    assert {c["method"] for c in rejected} == {"regex"} and all(not c["chosen"] for c in rejected)
    assert any(s.startswith("Sending back to research: Rejected") for s in first.summaries("decision"))
    assert any(s.startswith("Passed: 1200 × 600 × 750 mm (box), confidence 0.75 (medium)") for s in first.summaries("decision"))
    assert state["retry_research"] is False


def test_research_finding_nothing_brings_back_the_packed_size():
    web = packed_page()
    web.research_result = research_answer()  # never finds anything
    first, state = run(web)
    assert [r.round for r in web.research_requests] == [1]  # nothing found: no second round
    assert state["research_rounds"] == 1 and state["retry_research"] is False
    assert first.interrupt is not None and first.interrupt["dims"] is not None  # the packed size is back
    assert first.interrupt["confidence"] == pytest.approx(0.5)  # 0.80 − 0.30
    assert "No more research: using the packed size the source gave, with a warning" in first.summaries("decision")
    assert any("may be the packed size" in s for s in first.summaries("warning"))
    assert first.kinds("verifier").count("node_start") == 2


def test_still_missing_is_not_sent_back_to_research():
    web = FakeWeb([page(product_page(diameter=20))])  # a pot: no height
    web.research_result = research_answer(found("cylinder", method="store_page", diameter=200))  # nothing new
    first, state = run(web)
    assert len(web.research_requests) == 1 and state["retry_research"] is False
    assert "Not passed: Still missing: height. You'll check and fill in the dimensions." in first.summaries("decision")


def test_at_most_two_research_rounds():
    web = FakeWeb([page(product_page())])
    widths = iter([1200, 1210, 1220])

    def misquoting(request: ResearchRequest) -> Research:  # a new misquote every round: always actionable
        width = next(widths)
        return research_answer(found(width=width, depth=600, height=750),
                               texts={SPEC_URL: f"W-100 spec sheet: {width + 50} x 600 x 750 mm"})(request)

    web.research_result = misquoting
    first, state = run(web)
    assert [r.round for r in web.research_requests] == [1, 2]
    assert "is not in the text of" in (web.research_requests[1].feedback or "")
    assert state["research_rounds"] == 2 and state["retry_research"] is False
    assert first.kinds("verifier").count("node_start") == 2
    assert any(s.startswith("Not passed: Rejected") for s in first.summaries("decision"))


def test_source_texts_never_reach_the_checkpoint():
    web = FakeWeb([page(product_page())])
    web.research_result = research_answer(found(width=1200, depth=600, height=750),
                                          texts={SPEC_URL: "W-100 spec. 1200 x 600 x 750 mm"})
    _, state = run(web)
    assert state["source_texts"] == {}


def test_a_misquote_against_the_fetched_text_is_rejected_and_retried():
    web = FakeWeb([page(product_page())])
    web.research_result = research_answer(found(width=1200, depth=600, height=750),
                                          texts={SPEC_URL: "W-100 spec sheet: 1250 x 600 x 750 mm"})
    first, _ = run(web)
    assert len(web.research_requests) == 2
    assert "is not in the text of" in (web.research_requests[1].feedback or "")
    assert first.interrupt is not None and first.interrupt["dims"] is None


# --- the judge ---------------------------------------------------------------------------------------------


def test_variant_judge_yes_uses_the_source_at_a_lower_base():
    web = FakeWeb([page(product_page())])
    web.research_result = research_answer(at(OTHER_URL, method="retailer_page", match="likely", width=1200, depth=600, height=750))
    web.judge_answers = {"variant": [Verdict("yes", "Same W-100 desk.", JUDGE_USAGE)]}
    first, state = run(web)
    assert first.interrupt is not None and first.interrupt["dims"] == BOX
    assert first.interrupt["confidence"] == pytest.approx(0.5) and first.interrupt["confidence_level"] == "low"
    assert len(web.judge_questions) == 1 and web.judge_questions[0].source_url == OTHER_URL  # type: ignore[union-attr]
    assert "Asking the judge (Sonnet): is other.test about this exact product?" in first.summaries("tool_call")
    judged = next(e for e in first.events if e["summary"].startswith("Judge: yes"))
    assert judged["cost_usd_estimate"] == pytest.approx(0.0036)
    assert state["usage"]["llm_calls"] == 3  # Haiku, research, the judge


def test_variant_judge_no_rejects_the_source():
    web = FakeWeb([page(product_page())])
    web.research_result = research_answer(at(OTHER_URL, method="retailer_page", width=1200, depth=600, height=750))
    web.judge_answers = {"variant": [Verdict("no", "This is the W-200.", JUDGE_USAGE)] * 2}
    first, _ = run(web)
    assert first.interrupt is not None and first.interrupt["dims"] is None
    assert any("describes a different product or variant (This is the W-200.)" in s for s in first.summaries("warning"))


def test_without_a_judge_an_unidentified_source_is_not_used():
    web = FakeWeb([page(product_page())])
    web.research_result = research_answer(at(OTHER_URL, method="retailer_page", width=1200, depth=600, height=750))
    first, _ = run(web)
    assert first.interrupt is not None and first.interrupt["dims"] is None
    assert "No judge available for other.test (AI budget or scan limits)" in first.summaries("decision")
    assert any("couldn't confirm that other.test describes this exact product" in s for s in first.summaries("warning"))


def test_packed_judge_decides_words_near_the_quote():
    web = FakeWeb([page(product_page())])
    text = "W-100 desk. Shipping carton and assembly guide. Size: 1200 x 600 x 750 mm. Oak."
    web.research_result = research_answer(found(width=1200, depth=600, height=750), texts={SPEC_URL: text})
    web.judge_answers = {"packed": [Verdict("assembled", "The desk's own size.", CallUsage(HAIKU, cost_usd=0.0002))]}
    first, _ = run(web)
    assert first.interrupt is not None and first.interrupt["dims"] == BOX
    assert first.interrupt["confidence"] == pytest.approx(0.75)  # no warning left
    assert any(s.startswith("Asking the judge (Haiku): assembled or packed size?") for s in first.summaries("tool_call"))


def test_no_judge_calls_once_the_cost_cap_is_reached():
    web = FakeWeb([page(product_page(width=120, depth=60, height=75))])  # complete on the page: no research
    web.judge_answers = {"variant": [], "packed": []}
    web.research_result = research_answer()
    first, _ = run(web, usage={**empty_usage(), "cost_usd": 0.10})
    assert web.judge_questions == []
    assert first.interrupt is not None and first.interrupt["dims"] == BOX


# --- category norms ------------------------------------------------------------------------------------------


STOOL = CategoryNorm("stool", "stool", "box", {}, {"height": 500}, {})
DESK = CategoryNorm("desk", "desk", "box", {"length": 600, "width": 350, "height": 650},
                    {"length": 2400, "width": 1700, "height": 1300}, {"length/width": [1.0, 4.5]})


def desk_page() -> FakeWeb:
    return FakeWeb([page(product_page(name="Oak desk 120", width=120, depth=60, height=75))])


def test_norms_outside_the_range_cost_point_four():
    web = desk_page()
    web.norms = FakeNorms(STOOL, answer="stool")
    first, state = run(web)
    assert first.interrupt is not None and first.interrupt["confidence"] == pytest.approx(0.50)  # 0.90 − 0.40
    assert "Outside category norms: height 750 mm is above the usual 500 mm for a stool" in first.summaries("warning")
    assert state["retry_research"] is False  # outside the norms is a warning, never a research retry


def test_the_title_is_classified_once_and_a_plausible_size_keeps_its_score():
    web = desk_page()
    web.norms = FakeNorms(DESK, answer="desk")
    first, state = run(web)
    assert web.norms.titles == ["Oak desk 120"]
    assert "Classifying the product (Haiku): “Oak desk 120”" in first.summaries("tool_call")
    assert "Category: desk" in first.summaries("tool_result")
    assert "Size is plausible for a desk" in first.summaries("decision")
    assert first.interrupt is not None and first.interrupt["confidence"] == pytest.approx(0.9)
    assert state["category_id"] == "desk"
    assert state["usage"]["llm_calls"] == 1 and state["usage"]["cost_usd"] == pytest.approx(CLASSIFY_USAGE.cost_usd)


def test_unknown_category_is_not_checked():
    web = desk_page()
    web.norms = FakeNorms(DESK, answer="unknown", reason="the classifier ran out of time", usage=None)
    first, state = run(web)
    assert "Category: unknown (the classifier ran out of time)" in first.summaries("tool_result")
    assert "Category unknown: size plausibility not checked" in first.summaries("decision")
    assert first.interrupt is not None and first.interrupt["confidence"] == pytest.approx(0.9)
    assert state["category_id"] == "unknown"


def test_a_category_from_an_earlier_round_is_not_asked_again():
    web = desk_page()
    web.norms = FakeNorms(DESK, answer="stool")
    first, _ = run(web, category_id="desk")
    assert web.norms.titles == []
    assert "Size is plausible for a desk" in first.summaries("decision")


def test_no_ai_budget_means_no_classification():
    web = desk_page()
    web.norms = FakeNorms(DESK, answer="desk")
    first, state = run(web, llm_allowed=False)
    assert web.norms.titles == []
    assert "No AI budget to classify the product: size plausibility not checked" in first.summaries("decision")
    assert "category_id" not in state


def test_the_category_is_published_with_the_confirmation():
    web = desk_page()
    web.norms = FakeNorms(DESK, answer="desk")

    async def main():
        graph = compile_graph(InMemorySaver())
        first = await drive(graph, START, web)
        assert first.interrupt is not None
        await drive(graph, Command(resume=first.interrupt["dims"]), web)

    asyncio.run(main())
    assert web.published[0]["category_id"] == "desk"


def test_without_norms_plausibility_is_not_checked():
    first, _ = run(FakeWeb())
    assert "No category norms yet: size plausibility not checked" in first.summaries("decision")
    assert first.interrupt is not None and first.interrupt["confidence"] == pytest.approx(0.9)


def test_build_graph_takes_another_parse_node():
    async def no_dims(state, runtime):
        return {"page": {"url": state["url"]}, "identity": {}, "candidates": [], "dims": None, "missing": ["shape"]}

    web = FakeWeb()  # the page has a complete size, but this parse step reports none

    async def main():
        graph = compile_graph(InMemorySaver(), no_dims)
        return await drive(graph, START, web)

    first = asyncio.run(main())
    assert first.interrupt is not None and first.interrupt["dims"] is None
    assert "Web research is switched off; asking you for the missing dimensions" in first.summaries("decision")


def test_parse_without_dims_drops_the_pages_sizes_but_keeps_the_product():
    from app.graph.nodes.parse import parse_without_dims

    web = FakeWeb()  # the page has a complete JSON-LD size
    web.research_result = research_answer(found(width=1200, depth=600, height=750))

    async def main():
        graph = compile_graph(InMemorySaver(), parse_without_dims)
        return await drive(graph, START, web)

    first = asyncio.run(main())
    request = web.research_requests[0]
    assert request.found is None and request.identity["mpn"] == "W-100"  # identity kept, sizes gone
    assert "--force-research: ignoring the page's dimensions" in first.summaries("decision")
    assert first.interrupt is not None and first.interrupt["dims"] == BOX  # research's size
    assert all(c["method"] == "research" for c in first.interrupt["evidence"])


def test_a_source_the_judge_cant_confirm_goes_to_the_form_without_a_second_round():
    web = FakeWeb([page(product_page())])
    web.research_result = research_answer(at(OTHER_URL, method="retailer_page", match="likely", width=1200, depth=600, height=750))
    web.judge_answers = {"variant": [Verdict("unclear", "Colour not stated.", JUDGE_USAGE)]}
    first, state = run(web)
    assert len(web.research_requests) == 1 and state["retry_research"] is False
    assert first.interrupt is not None and first.interrupt["dims"] is None
    offered = [c for c in first.interrupt["evidence"] if c.get("to_check")]
    assert {c["axis"] for c in offered} == {"width", "depth", "height"} and not any(c["chosen"] for c in offered)
    assert not any(s.startswith("Sending back to research") for s in first.summaries("decision"))


def test_the_second_round_hears_what_the_first_one_did():
    web = FakeWeb([page(product_page())])
    misquote = research_answer(found(width=1200, depth=600, height=750), texts={SPEC_URL: "W-100 spec: 1250 x 600 x 750 mm"})

    def logged(request: ResearchRequest) -> Research:
        result = misquote(request)
        result.log = {"searches": [f"W-100 dimensions round {request.round}"], "reads": [SPEC_URL], "rendered": False}
        return result

    web.research_result = logged
    _, state = run(web)
    assert [r.earlier for r in web.research_requests] == [
        None, {"searches": ["W-100 dimensions round 1"], "reads": [SPEC_URL], "rendered": False}]
    assert state["research_log"] == {"searches": ["W-100 dimensions round 1", "W-100 dimensions round 2"],
                                     "reads": [SPEC_URL], "rendered": False}
