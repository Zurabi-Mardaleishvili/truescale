"""Diagram candidates end to end: the research agent's read_dimension_diagram tool, the graph's merge, the verifier."""

import asyncio
from typing import Any

from app.budget.scan import ScanCaps, empty_usage
from app.graph.nodes.research import merge, to_candidates
from app.llm.claude import SONNET, CallUsage, Claude
from app.llm.diagram import DiagramAnswer, DiagramReading, to_reading
from app.llm.extract import LlmEvent
from app.llm.research import DIAGRAM_PROMPT, SYSTEM_PROMPT, TOOL_NAME, ResearchCandidate, earlier_text, research_dimensions
from app.tools.diagram_tool import READ_DIAGRAM_TOOL
from app.tools.urls import same_page_key
from app.verify.assess import check_candidate, decide
from app.verify.confidence import DIAGRAM_ID, DIAGRAM_STORE, source_base
from app.verify.rules import corroborated, is_external, unit_assumed
from tests.claude_fakes import FakeAnthropic
from tests.test_research import URL, report, request, search, turn

IMAGE = "https://cdn.shop.test/files/etd2-dimensions.png"
PHOTO = "https://cdn.shop.test/files/etd2.jpg"
MAKER_PAGE = "https://maker.test/etd2"
USAGE = CallUsage(SONNET, input_tokens=2500, output_tokens=300, cost_usd=0.008, duration_ms=4000)
EVIDENCE = "W 1200; D 600; H 1080"
TEXT = "W 1200\nD 600\nH 1080\nAll dimensions in mm"


def reading(url: str = IMAGE, unit_note: str = "All dimensions in mm") -> DiagramReading:
    dims = [{"label": "W 1200", "axis": "width", "value": 1200, "unit": "mm"},
            {"label": "D 600", "axis": "depth", "value": 600, "unit": "mm"},
            {"label": "H 1080", "axis": "height", "value": 1080, "unit": "mm"}]
    answer = DiagramAnswer.model_validate({"is_drawing": True, "shape": "box", "dimensions": dims, "unit_note": unit_note,
                                           "product_text": "", "several_variants": False, "note": ""})
    return to_reading(url, answer, USAGE)


class Reader:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, url: str, product: str | None, timeout_s: float) -> DiagramReading:
        self.calls.append(url)
        return reading(url)


def diagram_candidate(url: str = IMAGE, evidence: str = EVIDENCE, method: str = "diagram") -> dict[str, Any]:
    return {"shape": "box", "dims": [{"axis": "width", "value_mm": 1200}, {"axis": "depth", "value_mm": 600},
                                     {"axis": "height", "value_mm": 1080}],
            "unit": "mm", "packed": False, "source_url": url, "evidence": evidence, "method": method,
            "match": "exact", "note": ""}


def read_call(url: str = IMAGE, block_id: str = "toolu_d1") -> dict[str, Any]:
    return {"type": "tool_use", "id": block_id, "name": READ_DIAGRAM_TOOL["name"], "input": {"image_url": url}}


def run(fake: FakeAnthropic, reader: Reader | None, **changes: Any):
    events: list[LlmEvent] = []
    changes.setdefault("images", (PHOTO, IMAGE))
    result = asyncio.run(research_dimensions(Claude(fake), request(read_diagram=reader, **changes), events.append))
    return result, events


# --- the research agent -----------------------------------------------------------------------------


def test_the_tool_and_its_prompt_only_come_with_the_flag():
    fake = FakeAnthropic(turn(report([])), turn(report([])))
    run(fake, None)
    run(fake, Reader())
    without, with_reader = fake.requests
    assert READ_DIAGRAM_TOOL["name"] not in [t.get("name") for t in without["tools"]]
    assert without["system"][0]["text"] == SYSTEM_PROMPT and PHOTO not in without["messages"][0]["content"]
    names = [t.get("name") for t in with_reader["tools"]]
    assert names[-2:] == [READ_DIAGRAM_TOOL["name"], TOOL_NAME]
    assert with_reader["system"][0]["text"] == SYSTEM_PROMPT + DIAGRAM_PROMPT
    assert f"- {PHOTO}\n- {IMAGE}" in with_reader["messages"][0]["content"]
    assert "read_dimension_diagram: up to 3 images" in with_reader["messages"][0]["content"]


def test_a_read_drawing_becomes_a_diagram_candidate_and_its_call_is_counted():
    reader = Reader()
    fake = FakeAnthropic(turn(read_call()), turn(report([diagram_candidate()])))
    result, events = run(fake, reader)
    assert result.outcome == "found" and reader.calls == [IMAGE]
    assert result.candidates[0].method == "diagram"
    assert USAGE in result.calls and result.usage["llm_calls"] == 3  # two agent turns and the vision call
    assert result.usage["tool_calls"] == 2
    assert result.texts == {IMAGE: TEXT}  # the store page's own text was never read in this run
    assert result.diagram_pages == {IMAGE: URL}
    assert result.log["diagrams"] == [IMAGE]
    tool_result = fake.requests[1]["messages"][-1]["content"][0]
    assert not tool_result["is_error"] and EVIDENCE in tool_result["content"]
    texts = [e.summary for e in events]
    assert any(s.startswith("Reading a dimension drawing (Sonnet)") for s in texts)
    assert "Drawing read: width 1200 mm, depth 600 mm, height 1080 mm" in texts


def test_a_diagram_candidate_needs_an_image_read_in_this_run():
    reader = Reader()
    seen = turn(*search(urls=(IMAGE,)), report([diagram_candidate()]), searches=1)  # seen in a search, never read
    fake = FakeAnthropic(seen, turn(report([])))
    result, _ = run(fake, reader)
    feedback = fake.requests[1]["messages"][-1]["content"][0]["content"]
    assert "needs an image you read with read_dimension_diagram" in feedback and result.candidates == []


def test_a_read_image_must_be_reported_as_a_diagram():
    fake = FakeAnthropic(turn(read_call()), turn(report([diagram_candidate(method="retailer_page")])), turn(report([])))
    run(fake, Reader())
    assert "is an image you read: use method diagram" in fake.requests[2]["messages"][-1]["content"][0]["content"]


def test_a_misquoted_drawing_is_rejected_by_the_report_check():
    fake = FakeAnthropic(turn(read_call()), turn(report([diagram_candidate(evidence="W 1200; D 600; H 1080 mm")])),
                         turn(report([])))
    run(fake, Reader())
    assert "is not in the text of" in fake.requests[2]["messages"][-1]["content"][0]["content"]


def test_no_read_when_the_scan_cap_is_reached():
    reader = Reader()
    fake = FakeAnthropic(turn(read_call()))  # this turn alone costs about $0.003
    result, _ = run(fake, reader, caps=ScanCaps(max_cost_usd=0.002), usage=empty_usage())
    assert reader.calls == [] and result.outcome == "cap"
    assert "No budget left to read images" in result.messages[-1]["content"][0]["content"]


def test_later_rounds_hear_which_images_were_read():
    text = earlier_text({"searches": [], "reads": [], "rendered": False, "diagrams": [IMAGE]})
    assert text is not None and f"read these images with read_dimension_diagram: {IMAGE}" in text


def test_no_tool_once_the_scan_read_its_images():
    earlier = {"searches": [], "reads": [], "rendered": False, "diagrams": ["a", "b", "c"]}
    fake = FakeAnthropic(turn(report([])))
    run(fake, Reader(), earlier=earlier)
    assert READ_DIAGRAM_TOOL["name"] not in [t.get("name") for t in fake.requests[0]["tools"]]


# --- the graph's merge ----------------------------------------------------------------------------------


def found() -> ResearchCandidate:
    return ResearchCandidate.model_validate(diagram_candidate())


def test_diagram_candidates_keep_their_method_and_page():
    out = to_candidates(found(), URL)
    assert {c["method"] for c in out} == {"diagram"} and {c["page_url"] for c in out} == {URL}
    assert out[0]["field"] == "a dimension drawing" and out[0]["source_url"] == IMAGE


def test_merge_fills_the_box_from_a_drawing():
    candidates, dims, missing = merge([], [found()], {IMAGE: URL})
    assert dims == {"shape": "box", "length_mm": 1200, "width_mm": 600, "height_mm": 1080} and missing == []
    assert all(c["chosen"] and c["page_url"] == URL for c in candidates)


# --- the verifier -----------------------------------------------------------------------------------------


def graph_candidate(axis: str, mm: float, page_url: str = URL, evidence: str = EVIDENCE, **extra: Any) -> dict[str, Any]:
    return {"axis": axis, "value_mm": mm, "method": "diagram", "field": "a dimension drawing", "evidence": evidence,
            "source_url": IMAGE, "page_url": page_url, "unit": "mm", "chosen": True, "source_kind": "diagram", **extra}


def box(page_url: str = URL, **extra: Any) -> list[dict[str, Any]]:
    return [graph_candidate(a, v, page_url, **extra) for a, v in (("width", 1200), ("depth", 600), ("height", 1080))]


BOX = {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 1080.0}


def test_the_stores_own_drawing_is_not_external_and_scores_its_own_base():
    texts = {same_page_key(IMAGE): TEXT}
    check = check_candidate(0, box()[0], texts, ["etd2"], URL)
    assert not check.external and check.identifier == "n/a" and check.problems == []
    assert check.base.value == DIAGRAM_STORE
    decision = decide(box(), BOX, [], [check_candidate(i, c, texts, ["etd2"], URL) for i, c in enumerate(box())], False)
    assert decision.passed and decision.score.value == DIAGRAM_STORE and decision.warnings == []


def test_a_quote_not_printed_on_the_drawing_is_rejected():
    texts = {same_page_key(IMAGE): "W 1250\nD 600\nH 1080"}
    check = check_candidate(0, box()[0], texts, ["etd2"], URL)
    assert check.problems == [f"the quote “{EVIDENCE}” is not in the text of {IMAGE}"]


def test_a_drawing_without_a_printed_unit_gets_a_warning():
    texts = {same_page_key(IMAGE): "W 1200\nD 600\nH 1080"}
    candidates = box()
    checks = [check_candidate(i, c, texts, [], URL) for i, c in enumerate(candidates)]
    assert all(k.unit_assumed for k in checks)
    decision = decide(candidates, BOX, [], checks, False)
    assert decision.candidates[0]["warning"] == "the drawing prints no unit (read as mm)"
    assert decision.score.value == round(DIAGRAM_STORE - 0.30, 2)


def test_a_unit_in_the_quote_or_on_the_drawing_is_enough():
    assert not unit_assumed(graph_candidate("width", 1200), TEXT)
    assert not unit_assumed(graph_candidate("width", 1200, evidence="W 120 cm"), "W 120 cm")
    assert unit_assumed(graph_candidate("width", 1200), "W 1200")
    assert not unit_assumed({"method": "research", "evidence": "1200"}, "1200")


def test_a_drawing_on_another_site_needs_the_model_on_its_page():
    image = "https://maker.test/img/drawing-7.png"  # the URL names no model
    texts = {same_page_key(image): TEXT, same_page_key(MAKER_PAGE): "Kingsmith ETD2 specifications"}
    candidate = {**box(MAKER_PAGE)[0], "source_url": image}
    assert is_external(candidate, URL)
    check = check_candidate(0, candidate, texts, ["etd2"], URL)
    assert check.identifier == "match" and check.base.value == DIAGRAM_ID
    texts[same_page_key(MAKER_PAGE)] = "Another desk"
    assert check_candidate(0, candidate, texts, ["etd2"], URL).identifier == "missing"


def test_diagram_bases():
    assert source_base("diagram").value == DIAGRAM_STORE
    assert source_base("diagram", external=True, identifier="match").value == DIAGRAM_ID
    assert source_base("diagram", external=True, identifier="judged_same").value == 0.50
    assert source_base("diagram", external=True).value == 0.50


def test_the_stores_drawing_does_not_corroborate_the_stores_text():
    store_text = [{"axis": a, "value_mm": v, "method": "regex", "field": "", "evidence": "120x60x108", "source_url": URL,
                   "chosen": True} for a, v in (("width", 1200), ("depth", 600), ("height", 1080))]
    assert not corroborated(BOX, URL, [*store_text, *box()])
    assert corroborated(BOX, URL, [*store_text, *box(MAKER_PAGE)])


class SlowReader(Reader):
    async def __call__(self, url: str, product: str | None, timeout_s: float) -> DiagramReading:
        self.calls.append(url)
        raise TimeoutError


def test_a_vision_timeout_uses_up_the_scans_time():
    fake = FakeAnthropic(turn(read_call()))
    result, events = run(fake, SlowReader())
    assert result.outcome == "cap" and "time" in result.reason
    assert "The dimension drawing reader ran out of time" in [e.summary for e in events]


def test_a_refused_image_is_not_announced_as_read():
    fake = FakeAnthropic(turn(read_call("https://evil.test/x.png")), turn(report([])))
    _, events = run(fake, Reader())
    assert not any(e.summary.startswith("Reading a dimension drawing") for e in events)
