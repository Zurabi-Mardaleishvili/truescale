"""The research agent loop (app/llm/research.py) against a scripted Anthropic client."""

import asyncio
from typing import Any

import httpx
import pytest
from anthropic import APIStatusError

from app.budget.scan import WEB_FETCH_TOOL, WEB_SEARCH_TOOL, ScanCaps, empty_usage
from app.llm.claude import SONNET, Claude
from app.llm.extract import LlmEvent
from app.llm.research import (
    REPORT_TOOL,
    SYSTEM_PROMPT,
    TOOL_NAME,
    BlockReporter,
    Research,
    ResearchRequest,
    Sources,
    earlier_text,
    merge_logs,
    parse_report,
    research_dimensions,
    user_message,
)
from app.tools.browser import RenderResult
from app.verify.rules import numbers_in, stated_in
from tests.claude_fakes import FakeAnthropic, message

URL = "https://shop.test/products/desk-etd2"
SPEC_URL = "https://maker.test/etd2/specs"
SPEC_TEXT = "Kingsmith ETD2 specifications\nTable top: 120 x 60 cm\nHeight range: 72 - 108 cm\nWeight 28 kg"
IDENTITY = {"brand": "Kingsmith", "model": "ETD2", "sku": "50703"}

CANDIDATE: dict[str, Any] = {
    "shape": "box",
    "dims": [{"axis": "width", "value_mm": 1200}, {"axis": "depth", "value_mm": 600}, {"axis": "height", "value_mm": 1080}],
    "unit": "cm",
    "packed": False,
    "source_url": SPEC_URL,
    "evidence": "Table top: 120 x 60 cm Height range: 72 - 108 cm",
    "method": "manufacturer_page",
    "match": "exact",
}


def search(block_id: str = "srvtoolu_s1", query: str = "Kingsmith ETD2 dimensions", urls: tuple[str, ...] = (SPEC_URL,)) -> list[dict[str, Any]]:
    return [
        {"type": "server_tool_use", "id": block_id, "name": "web_search", "input": {"query": query}},
        {"type": "web_search_tool_result", "tool_use_id": block_id, "content": [
            {"type": "web_search_result", "url": u, "title": "Specs", "encrypted_content": "x"} for u in urls
        ]},
    ]


def fetch(url: str = SPEC_URL, text: str = SPEC_TEXT, block_id: str = "srvtoolu_f1") -> list[dict[str, Any]]:
    return [
        {"type": "server_tool_use", "id": block_id, "name": "web_fetch", "input": {"url": url}},
        {"type": "web_fetch_tool_result", "tool_use_id": block_id, "content": {
            "type": "web_fetch_result", "url": url,
            "content": {"type": "document", "title": "ETD2 specifications",
                        "source": {"type": "text", "media_type": "text/plain", "data": text}},
        }},
    ]


def report(candidates: list[dict[str, Any]] | None = None, block_id: str = "toolu_r1", summary: str = "Found on the maker's page") -> dict[str, Any]:
    data = {"candidates": [CANDIDATE] if candidates is None else candidates, "summary": summary}
    return {"type": "tool_use", "id": block_id, "name": TOOL_NAME, "input": data}


def turn(*blocks: dict[str, Any], stop: str = "tool_use", searches: int = 0, fetches: int = 0, **usage: Any):
    server = {"web_search_requests": searches, "web_fetch_requests": fetches}
    return message(list(blocks), stop_reason=stop, model=SONNET, server_tool_use=server, **usage)


def request(**changes: Any) -> ResearchRequest:
    base: dict[str, Any] = dict(
        url=URL, final_url=None, name="Kingsmith ETD2 desk", identity=IDENTITY, found=None,
        feedback=None, round=1, usage=empty_usage(), caps=ScanCaps(),
    )
    base.update(changes)
    return ResearchRequest(**base)


def run(fake: FakeAnthropic, **changes: Any) -> tuple[Research, list[LlmEvent]]:
    events: list[LlmEvent] = []
    result = asyncio.run(research_dimensions(Claude(fake), request(**changes), events.append))
    return result, events


def summaries(events: list[LlmEvent], kind: str | None = None) -> list[str]:
    return [e.summary for e in events if kind is None or e.kind == kind]


# --- the request -------------------------------------------------------------------------


def test_report_tool_is_strict_and_closed():
    assert REPORT_TOOL["strict"] is True
    schema = REPORT_TOOL["input_schema"]
    item = schema["properties"]["candidates"]["items"]
    assert schema["additionalProperties"] is False and item["additionalProperties"] is False
    assert set(item["required"]) == {"shape", "dims", "unit", "packed", "source_url", "evidence", "method", "match", "note"}
    assert item["properties"]["match"]["enum"] == ["exact", "likely", "uncertain"]


def test_request_uses_sonnet_web_tools_and_no_forced_tool():
    fake = FakeAnthropic(turn(*search(), *fetch(), report(), searches=1, fetches=1))
    run(fake)
    sent = fake.requests[0]
    assert sent["model"] == SONNET
    assert "tool_choice" not in sent and "temperature" not in sent  # Sonnet 5.5 rejects both
    assert [t.get("type") or t["name"] for t in sent["tools"]] == [WEB_SEARCH_TOOL, WEB_FETCH_TOOL, TOOL_NAME]
    assert sent["tools"][0]["max_uses"] == 3 and sent["tools"][1]["max_uses"] == 3
    assert sent["system"][0]["text"] == SYSTEM_PROMPT and sent["system"][0]["cache_control"]
    assert sent["cache_control"] == {"type": "ephemeral"}  # the growing history is cached too


def test_render_page_is_offered_only_with_a_browser():
    async def render(url: str) -> RenderResult:
        raise AssertionError("not called")

    fake = FakeAnthropic(turn(report([]), stop="tool_use"))
    run(fake, render=render)
    assert "render_page" in [t["name"] for t in fake.requests[0]["tools"]]


def test_user_message_names_the_product_and_its_limits():
    tools = [{"type": WEB_SEARCH_TOOL, "name": "web_search", "max_uses": 2}, REPORT_TOOL]
    text = user_message(request(found="diameter 200 mm (cylinder); missing height"), tools)
    assert "<product>" in text and URL in text
    assert "Brand: Kingsmith" in text and "Model: ETD2" in text
    assert "Store SKU (internal to this store): 50703" in text
    assert "Size already read from the page: diameter 200 mm (cylinder); missing height" in text
    assert "web_search: up to 2 uses" in text
    assert "verifier_feedback" not in text


def test_later_rounds_include_the_verifier_feedback():
    text = user_message(request(feedback="Source names model ETD1, not ETD2.", round=2), [REPORT_TOOL])
    assert "<verifier_feedback>\nSource names model ETD1, not ETD2.\n</verifier_feedback>" in text


# --- server tool blocks become trace events ---------------------------------------------------


def test_searches_and_fetches_become_trace_events_in_order():
    fake = FakeAnthropic(turn(*search(), *fetch(), report(), searches=1, fetches=1))
    result, events = run(fake)
    assert summaries(events)[:4] == [
        "Searching the web: “Kingsmith ETD2 dimensions”",
        "1 results for “Kingsmith ETD2 dimensions”: maker.test",
        f"Reading {SPEC_URL}",
        "Read page “ETD2 specifications” (maker.test)",
    ]
    assert [e.kind for e in events[:4]] == ["tool_call", "tool_result", "tool_call", "tool_result"]
    turn_event = events[4]
    assert turn_event.summary == "Research agent (Sonnet) turn 1 done (tool_use, 1 search, 1 fetch)"
    assert turn_event.usage is not None and turn_event.usage.web_search_requests == 1
    assert sum(1 for e in events if e.usage is not None) == len(result.calls) == 1  # each call reported once


def test_failed_search_and_fetch_are_warnings():
    failed = [
        {"type": "server_tool_use", "id": "s", "name": "web_search", "input": {"query": "q"}},
        {"type": "web_search_tool_result", "tool_use_id": "s", "content": {"type": "web_search_tool_result_error", "error_code": "too_many_requests"}},
        {"type": "server_tool_use", "id": "f", "name": "web_fetch", "input": {"url": SPEC_URL}},
        {"type": "web_fetch_tool_result", "tool_use_id": "f", "content": {"type": "web_fetch_tool_result_error", "error_code": "url_not_accessible"}},
    ]
    _, events = run(FakeAnthropic(turn(*failed, report([]))))
    assert "Web search for “q” failed (too_many_requests)" in summaries(events, "warning")
    assert f"Couldn't read {SPEC_URL} (url_not_accessible)" in summaries(events, "warning")


def test_dynamic_filtering_code_is_reported():
    events: list[LlmEvent] = []
    BlockReporter(Sources(), events.append)({"type": "server_tool_use", "id": "c", "name": "code_execution", "input": {"code": "..."}})
    assert summaries(events) == ["Filtering search results with code"]


def test_a_block_that_cant_be_summarized_is_skipped():
    events: list[LlmEvent] = []
    BlockReporter(Sources(), events.append)({"type": "web_fetch_tool_result", "tool_use_id": "x", "content": None})
    assert all(e.kind in ("warning", "tool_result") for e in events)


# --- the answer --------------------------------------------------------------------------------


def test_a_valid_report_is_found():
    result, events = run(FakeAnthropic(turn(*search(), *fetch(), report(), searches=1, fetches=1)))
    assert result.outcome == "found"
    assert [d.value_mm for d in result.candidates[0].dims] == [1200, 600, 1080]
    assert result.reason == "Found on the maker's page"
    assert result.usage["web_searches"] == 1 and result.usage["web_fetches"] == 1
    assert result.usage["tool_calls"] == 1 and result.usage["llm_calls"] == 1
    assert result.usage["cost_usd"] > 0


def test_evidence_must_be_in_the_fetched_text():
    sources = Sources({SPEC_URL: SPEC_TEXT})
    with pytest.raises(ValueError, match="is not in the text"):
        parse_report({"candidates": [{**CANDIDATE, "evidence": "Table top: 120 x 60 cm, height 72 - 108 cm"}], "summary": ""}, sources)
    # whitespace, line breaks and case don't matter
    parse_report({"candidates": [{**CANDIDATE, "evidence": "table top:  120 x 60 CM\nheight range: 72 - 108 cm"}], "summary": ""}, sources)


def test_source_must_be_a_page_seen_in_this_run():
    with pytest.raises(ValueError, match="not a page you searched or read"):
        parse_report({"candidates": [{**CANDIDATE, "source_url": "https://elsewhere.test/x"}], "summary": ""}, Sources({SPEC_URL: None}))


def test_search_result_urls_count_as_seen_without_a_quote_check():
    parse_report({"candidates": [CANDIDATE], "summary": ""}, Sources({SPEC_URL: None}))


@pytest.mark.parametrize(("change", "error"), [
    ({"shape": "cylinder"}, "needs its diameter"),
    ({"dims": [{"axis": "diameter", "value_mm": 200}]}, "has no diameter"),
    ({"dims": [{"axis": "height", "value_mm": 10}, {"axis": "height", "value_mm": 20}]}, "at most once"),
    ({"dims": [{"axis": "height", "value_mm": 0}]}, "greater than 0"),
    ({"dims": [{"axis": "height", "value_mm": 90_000}]}, "less than or equal"),
    ({"evidence": "see the table"}, "quote the numbers"),
    ({"source_url": "maker.test/etd2"}, "not a web address"),
])
def test_inconsistent_candidates_are_rejected(change, error):
    with pytest.raises(ValueError, match=error):
        parse_report({"candidates": [{**CANDIDATE, **change}], "summary": ""}, Sources({SPEC_URL: None}))


def test_invalid_report_is_reprompted_once_with_the_error():
    bad = report([{**CANDIDATE, "evidence": "Table top: 120 x 60 cm, height 72 - 108 cm"}], block_id="toolu_bad")
    fake = FakeAnthropic(
        turn(*search(), *fetch(), bad, searches=1, fetches=1),
        turn(report(block_id="toolu_good")),
    )
    result, events = run(fake)
    assert result.outcome == "found" and len(result.calls) == 2
    first, second = fake.requests
    assert first["tools"] == second["tools"] and first["system"] == second["system"]  # fixed prefix
    assert second["messages"][:1] == first["messages"]  # append-only history
    feedback = second["messages"][2]["content"][0]
    assert feedback["tool_use_id"] == "toolu_bad" and feedback["is_error"] is True
    assert "is not in the text" in feedback["content"]
    assert any(s.startswith("Research agent (Sonnet)'s report failed validation") for s in summaries(events, "retry"))


def test_two_invalid_reports_give_no_candidates():
    bad = {**CANDIDATE, "source_url": "https://invented.test/specs"}
    fake = FakeAnthropic(turn(report([bad], block_id="a")), turn(report([bad], block_id="b")))
    result, _ = run(fake)
    assert result.outcome == "none" and result.candidates == []
    assert "failed validation twice" in result.reason


def test_an_empty_report_means_nothing_found():
    result, _ = run(FakeAnthropic(turn(report([], summary="No source names model ETD2."))))
    assert result.outcome == "none" and result.reason == "No source names model ETD2."


def test_ending_without_a_report_is_nudged_once():
    fake = FakeAnthropic(
        turn({"type": "text", "text": "I couldn't find it."}, stop="end_turn"),
        turn({"type": "text", "text": "Still nothing."}, stop="end_turn"),
    )
    result, events = run(fake)
    assert result.outcome == "none" and len(fake.requests) == 2
    assert fake.requests[1]["messages"][-1]["content"].startswith(f"Call {TOOL_NAME} now")
    assert result.reason == "Research agent (Sonnet) ended without reporting"


def test_pause_turn_is_resumed_without_a_new_user_message():
    fake = FakeAnthropic(turn(*search(), stop="pause_turn", searches=1), turn(report()))
    result, _ = run(fake)
    assert result.outcome == "found"
    messages = fake.requests[1]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]


def test_refusal_gives_no_candidates():
    result, _ = run(FakeAnthropic(turn({"type": "text", "text": ""}, stop="refusal")))
    assert result.outcome == "none" and "declined" in result.reason


# --- render_page ------------------------------------------------------------------------------


def rendered_page(url: str) -> RenderResult:
    return RenderResult(url=url, status=200, html="", text="Specs tab\nHeight: 108 cm", expanded=1, network_idle=True, duration_ms=900)


def test_render_page_result_goes_back_and_can_be_cited():
    calls: list[str] = []

    async def render(url: str) -> RenderResult:
        calls.append(url)
        return rendered_page(url)

    store = {**CANDIDATE, "dims": [{"axis": "height", "value_mm": 1080}], "source_url": URL,
             "evidence": "Height: 108 cm", "method": "store_page"}
    fake = FakeAnthropic(
        turn({"type": "tool_use", "id": "toolu_render", "name": "render_page", "input": {"url": URL}}),
        turn(report([store])),
    )
    result, events = run(fake, render=render)
    assert calls == [URL]
    tool_result = fake.requests[1]["messages"][2]["content"][0]
    assert tool_result["tool_use_id"] == "toolu_render" and not tool_result["is_error"]
    assert "Height: 108 cm" in tool_result["content"]
    assert result.outcome == "found" and result.usage["tool_calls"] == 2
    assert f"Opening the store's page in a browser: {URL}" in summaries(events, "tool_call")


def test_render_page_refuses_other_sites():
    async def render(url: str) -> RenderResult:
        raise AssertionError("must not open other sites")

    fake = FakeAnthropic(
        turn({"type": "tool_use", "id": "t", "name": "render_page", "input": {"url": "https://evil.test/"}}),
        turn(report([])),
    )
    run(fake, render=render)
    assert fake.requests[1]["messages"][2]["content"][0]["is_error"] is True


# --- caps (plan 3.8) ------------------------------------------------------------------------


def test_a_cap_reached_before_the_start_makes_no_call():
    used = {**empty_usage(), "input_tokens": 70_000}
    fake = FakeAnthropic()
    result, events = run(fake, usage=used)
    assert fake.requests == [] and result.outcome == "cap"
    assert summaries(events, "warning") == ["Research agent (Sonnet) stopped: this scan reached its token limit"]


def test_token_cap_hit_mid_run_ends_with_no_candidates():
    async def render(url: str) -> RenderResult:
        return rendered_page(url)

    fake = FakeAnthropic(turn({"type": "tool_use", "id": "t", "name": "render_page", "input": {"url": URL}}, input_tokens=61_000))
    result, _ = run(fake, render=render)
    assert len(fake.requests) == 1
    assert result.outcome == "cap" and result.candidates == []


def test_tool_call_cap_ends_the_run():
    async def render(url: str) -> RenderResult:
        return rendered_page(url)

    render_call = {"type": "tool_use", "id": "t", "name": "render_page", "input": {"url": URL}}
    fake = FakeAnthropic(turn(render_call))
    result, _ = run(fake, render=render, caps=ScanCaps(max_tool_calls=1))
    assert result.outcome == "cap" and "tool call limit" in result.reason


def test_web_searches_beyond_the_cap_end_the_run():
    async def render(url: str) -> RenderResult:
        return rendered_page(url)

    render_call = {"type": "tool_use", "id": "t", "name": "render_page", "input": {"url": URL}}
    fake = FakeAnthropic(turn(*search(), render_call, searches=4))
    result, _ = run(fake, render=render)
    assert result.outcome == "cap" and "web search limit" in result.reason


def test_used_up_web_tools_are_named_in_the_next_message():
    async def render(url: str) -> RenderResult:
        return rendered_page(url)

    render_call = {"type": "tool_use", "id": "t", "name": "render_page", "input": {"url": URL}}
    fake = FakeAnthropic(turn(*search(), render_call, searches=3), turn(report([])))
    run(fake, render=render)
    note = fake.requests[1]["messages"][2]["content"][-1]
    assert note["type"] == "text" and note["text"].startswith("No web_search uses are left")


def test_web_tools_offer_only_what_the_scan_has_left():
    used = {**empty_usage(), "web_searches": 3, "web_fetches": 1}
    fake = FakeAnthropic(turn(report([])))
    run(fake, usage=used)
    tools = fake.requests[0]["tools"]
    assert [t["name"] for t in tools] == ["web_fetch", TOOL_NAME] and tools[0]["max_uses"] == 2


def test_timeout_ends_with_no_candidates():
    fake = FakeAnthropic(TimeoutError())
    result, events = run(fake)
    assert result.outcome == "cap" and "ran out of time" in result.reason
    assert result.calls == []


def test_the_remaining_time_bounds_the_call():
    used = {**empty_usage(), "llm_ms": 59_990}

    class Hanging:
        def __init__(self) -> None:
            self.messages = self

        def stream(self, **params: Any):
            return _Hang()

    result, _ = asyncio.run(_run_with(Hanging(), used))
    assert result.outcome == "cap"


class _Hang:
    async def __aenter__(self):
        await asyncio.sleep(5)

    async def __aexit__(self, *exc: Any) -> None:
        return None


async def _run_with(client: Any, usage: Any) -> tuple[Research, list[LlmEvent]]:
    events: list[LlmEvent] = []
    return await research_dimensions(Claude(client), request(usage=usage), events.append), events


def test_api_errors_end_with_no_candidates():
    error = APIStatusError("overloaded", response=httpx.Response(529, request=httpx.Request("POST", "https://x")), body=None)
    result, _ = run(FakeAnthropic(error))
    assert result.outcome == "error" and result.candidates == []


# --- every value must be in the quote ------------------------------------------------------------


def test_numbers_in_reads_decimals_commas_and_fractions():
    assert numbers_in("84,7 × 59.6 cm") >= {84.7, 59.6}
    assert 1200 in numbers_in("1,200 mm") and 549.0 not in numbers_in("21 5/8\"")
    assert 21.625 in numbers_in('Length 21 5/8 "')
    assert 1234.5 in numbers_in("1,234.5 mm")


@pytest.mark.parametrize(("value_mm", "evidence", "ok"), [
    (1200, "Table top: 120 x 60 cm", True),       # cm
    (457.2, '18"D x 30"W x 28"H', True),          # inches
    (1092.2, '18"D x 30"W x 28"H', False),        # 43 in: not in the quote
    (549.275, 'Length 21 5/8 "', True),           # a mixed fraction
    (750, "Height: 75 cm (29.5 in)", True),
    (751, "Height: 75 cm", True),                 # within rounding
    (790, "Height: 75 cm", False),
])
def test_stated_in(value_mm, evidence, ok):
    assert stated_in(value_mm, numbers_in(evidence)) is ok


def test_a_value_missing_from_the_quote_is_rejected():
    tall = {**CANDIDATE, "dims": [{"axis": "height", "value_mm": 1150}]}
    with pytest.raises(ValueError, match="height 1150 mm not stated in the evidence quote"):
        parse_report({"candidates": [tall], "summary": ""}, Sources({SPEC_URL: None}))


def test_a_nested_search_query_is_still_reported():
    events: list[LlmEvent] = []
    reporter = BlockReporter(Sources(), events.append)
    reporter({"type": "server_tool_use", "id": "s", "name": "web_search", "input": {"params": {"query": "ETD2 size"}}})
    assert summaries(events) == ["Searching the web: “ETD2 size”"]


def test_match_is_required_and_closed():
    no_match = {k: v for k, v in CANDIDATE.items() if k != "match"}
    with pytest.raises(ValueError, match="match"):
        parse_report({"candidates": [no_match], "summary": ""}, Sources({SPEC_URL: None}))
    with pytest.raises(ValueError, match="match"):
        parse_report({"candidates": [{**CANDIDATE, "match": "probably"}], "summary": ""}, Sources({SPEC_URL: None}))


# --- the cost cap --------------------------------------------------------------------------------


def test_cost_cap_reached_before_a_request_stops_with_its_message():
    fake = FakeAnthropic()
    result, events = run(fake, usage={**empty_usage(), "cost_usd": 0.10})
    assert fake.requests == [] and result.outcome == "cap"
    assert summaries(events, "warning") == ["Stopped: this scan's cost limit was reached"]


def test_cost_cap_counts_cache_reads_and_writes_mid_run():
    async def render(url: str) -> RenderResult:
        return rendered_page(url)

    render_call = {"type": "tool_use", "id": "t", "name": "render_page", "input": {"url": URL}}
    # Few tokens over the token cap, but a big cache write and read: $2.50/M × 20k + $0.10/M × 30k = $0.053
    expensive = turn(render_call, input_tokens=10, output_tokens=10,
                     cache_creation_input_tokens=20_000, cache_read_input_tokens=30_000)
    fake = FakeAnthropic(expensive, turn(report([])))
    result, events = run(fake, render=render, caps=ScanCaps(max_cost_usd=0.05))
    assert len(fake.requests) == 1 and result.outcome == "cap"
    assert result.reason == "Stopped: this scan's cost limit was reached"
    assert result.usage["cost_usd"] == pytest.approx(0.053, abs=0.001)


# --- notes and earlier rounds ------------------------------------------------------------------


def test_a_long_note_is_cut_not_a_reason_to_reject():
    long_note = "Package size 45 x 24 x 56 cm left out. " * 10
    result, _ = run(FakeAnthropic(turn(*search(), *fetch(), report([{**CANDIDATE, "note": long_note}]), searches=1, fetches=1)))
    assert result.outcome == "found"
    note = result.candidates[0].note
    assert len(note) == 200 and note.endswith("…") and note.startswith("Package size 45 x 24 x 56 cm")


def test_the_run_logs_its_searches_reads_and_render():
    async def render(url: str) -> RenderResult:
        return rendered_page(url)

    fake = FakeAnthropic(
        turn(*search(query="Kingsmith ETD2 dimensions"), *fetch(), searches=1, fetches=1),
        turn({"type": "tool_use", "id": "toolu_render", "name": "render_page", "input": {"url": URL}}),
        turn(report()),
    )
    result, _ = run(fake, render=render)
    assert result.log == {"searches": ["Kingsmith ETD2 dimensions"], "reads": [SPEC_URL], "rendered": True}


def test_merge_logs_keeps_each_search_and_read_once_in_order():
    first = {"searches": ["a", "b"], "reads": ["u1"], "rendered": False}
    second = {"searches": ["b", "c"], "reads": ["u1", "u2"], "rendered": True}
    assert merge_logs(None, first) == first
    assert merge_logs(first, second) == {"searches": ["a", "b", "c"], "reads": ["u1", "u2"], "rendered": True}


def test_later_rounds_are_told_what_earlier_rounds_did():
    earlier = {"searches": ["KikkaBoo Goya 3800171225526 dimensions"], "reads": [SPEC_URL], "rendered": False}
    text = user_message(request(round=2, feedback="Rejected width.", earlier=earlier), [REPORT_TOOL])
    assert "- searched: “KikkaBoo Goya 3800171225526 dimensions”" in text
    assert f"- read: {SPEC_URL}" in text and "Don't repeat these searches and reads" in text
    assert "render_page" not in earlier_text(earlier)  # type: ignore[operator]
    assert earlier_text(None) is None
    assert earlier_text({"searches": [], "reads": [], "rendered": False}) is None
    assert "Earlier rounds" not in user_message(request(), [REPORT_TOOL])


def test_render_page_is_not_offered_again_once_an_earlier_round_rendered():
    async def render(url: str) -> RenderResult:
        raise AssertionError("not called")

    earlier = {"searches": [], "reads": [], "rendered": True}
    fake = FakeAnthropic(turn(report([]), stop="tool_use"))
    run(fake, render=render, round=2, earlier=earlier)
    assert "render_page" not in [t["name"] for t in fake.requests[0]["tools"]]
    assert "rendered the store's page with render_page (not available again)" in fake.requests[0]["messages"][0]["content"]
