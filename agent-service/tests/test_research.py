"""The research agent loop (app/llm/research.py) against a scripted OpenAI client."""

import asyncio
from typing import Any

import httpx
import pytest
from openai import APIStatusError

from app.budget.scan import WEB_SEARCH_TOOL, ScanCaps, empty_usage
from app.llm.client import LLM, SOL
from app.llm.extract import LlmEvent
from app.llm.research import (
    INCLUDE,
    REPORT_TOOL,
    SYSTEM_PROMPT,
    TOOL_NAME,
    ItemReporter,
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
from tests.llm_fakes import (
    FakeOpenAI,
    call_item,
    open_item,
    reasoning_item,
    refusal_item,
    response,
    search_item,
    text_item,
)

URL = "https://shop.test/products/desk-etd2"
SPEC_URL = "https://maker.test/etd2/specs"
SPEC_TEXT = "Kingsmith ETD2 specifications\nTable top: 120 x 60 cm\nHeight range: 72 - 108 cm\nWeight 28 kg"
IDENTITY = {"brand": "Kingsmith", "model": "ETD2", "sku": "50703"}
AGENT = "Research agent (Sol)"

CANDIDATE: dict[str, Any] = {
    "shape": "box",
    "dims": [{"axis": "width", "value_mm": 1200}, {"axis": "depth", "value_mm": 600}, {"axis": "height", "value_mm": 1080}],
    "unit": "cm",
    "packed": False,
    "source_url": SPEC_URL,
    "evidence": "Table top: 120 x 60 cm Height range: 72 - 108 cm",
    "method": "manufacturer_page",
    "match": "exact",
    "note": "",
}


def search(query: str = "Kingsmith ETD2 dimensions", urls: tuple[str, ...] = (SPEC_URL,), item_id: str = "ws_s1") -> dict[str, Any]:
    return search_item(query, list(urls), item_id=item_id)


def report(candidates: list[dict[str, Any]] | None = None, call_id: str = "call_r1",
           summary: str = "Found on the maker's page") -> dict[str, Any]:
    data = {"candidates": [CANDIDATE] if candidates is None else candidates, "summary": summary}
    return call_item(data, name=TOOL_NAME, call_id=call_id)


def render_call(url: str = URL, call_id: str = "call_render") -> dict[str, Any]:
    return call_item({"url": url}, name="render_page", call_id=call_id)


def turn(*items: dict[str, Any], **usage: Any):
    return response(list(items), model=SOL, **usage)


def request(**changes: Any) -> ResearchRequest:
    base: dict[str, Any] = dict(
        url=URL, final_url=None, name="Kingsmith ETD2 desk", identity=IDENTITY, found=None,
        feedback=None, round=1, usage=empty_usage(), caps=ScanCaps(),
    )
    base.update(changes)
    return ResearchRequest(**base)


def run(fake: FakeOpenAI, **changes: Any) -> tuple[Research, list[LlmEvent]]:
    events: list[LlmEvent] = []
    result = asyncio.run(research_dimensions(LLM(fake), request(**changes), events.append))
    return result, events


def summaries(events: list[LlmEvent], kind: str | None = None) -> list[str]:
    return [e.summary for e in events if kind is None or e.kind == kind]


async def render_ok(url: str) -> RenderResult:
    return rendered_page(url)


def rendered_page(url: str) -> RenderResult:
    return RenderResult(url=url, status=200, html="", text="Specs tab\nHeight: 108 cm", expanded=1, network_idle=True, duration_ms=900)


def outputs(sent: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in sent["input"] if item.get("type") == "function_call_output"]


# --- the request -------------------------------------------------------------------------


def test_report_tool_is_strict_and_closed():
    assert REPORT_TOOL["strict"] is True and REPORT_TOOL["type"] == "function"
    schema = REPORT_TOOL["parameters"]
    item = schema["properties"]["candidates"]["items"]
    assert schema["additionalProperties"] is False and item["additionalProperties"] is False
    assert set(item["required"]) == set(item["properties"]) == {
        "shape", "dims", "unit", "packed", "source_url", "evidence", "method", "match", "note"}
    assert set(schema["required"]) == set(schema["properties"])  # strict mode needs every property required
    assert item["properties"]["match"]["enum"] == ["exact", "likely", "uncertain"]


def test_request_uses_sol_web_search_and_no_forced_tool():
    fake = FakeOpenAI(turn(search(), open_item(SPEC_URL), report()))
    run(fake)
    sent = fake.requests[0]
    assert sent["model"] == SOL and sent["store"] is False
    assert "tool_choice" not in sent and "temperature" not in sent
    assert sent["tools"][0] == WEB_SEARCH_TOOL and [t.get("name") for t in sent["tools"][1:]] == [TOOL_NAME]
    assert sent["max_tool_calls"] == ScanCaps().web_max_calls  # the scan's web calls bound each response
    assert sent["include"] == list(INCLUDE)
    assert sent["instructions"] == SYSTEM_PROMPT
    assert "web_fetch" not in SYSTEM_PROMPT


def test_render_page_is_offered_only_with_a_browser():
    async def render(url: str) -> RenderResult:
        raise AssertionError("not called")

    fake = FakeOpenAI(turn(report([])))
    run(fake, render=render)
    assert "render_page" in [t.get("name") for t in fake.requests[0]["tools"]]


def test_user_message_names_the_product_and_its_limits():
    text = user_message(request(found="diameter 200 mm (cylinder); missing height"), [REPORT_TOOL], web_calls=2)
    assert "<product>" in text and URL in text
    assert "Brand: Kingsmith" in text and "Model: ETD2" in text
    assert "Store SKU (internal to this store): 50703" in text
    assert "Size already read from the page: diameter 200 mm (cylinder); missing height" in text
    assert "web_search: up to 2 calls (searches and page reads together)" in text
    assert "verifier_feedback" not in text
    assert "no web tools left" in user_message(request(), [REPORT_TOOL], web_calls=0)


def test_later_rounds_include_the_verifier_feedback():
    text = user_message(request(feedback="Source names model ETD1, not ETD2.", round=2), [REPORT_TOOL], web_calls=3)
    assert "<verifier_feedback>\nSource names model ETD1, not ETD2.\n</verifier_feedback>" in text


# --- web search items become trace events -------------------------------------------------


def test_searches_and_page_reads_become_trace_events_in_order():
    fake = FakeOpenAI(turn(search(), open_item(SPEC_URL), report()))
    result, events = run(fake)
    assert summaries(events)[:3] == [
        "Searching the web: “Kingsmith ETD2 dimensions”",
        "1 results for “Kingsmith ETD2 dimensions”: maker.test",
        f"Reading {SPEC_URL}",
    ]
    assert [e.kind for e in events[:3]] == ["tool_call", "tool_result", "tool_call"]
    turn_event = events[3]
    assert turn_event.summary == f"{AGENT} turn 1 done (tool_use, 1 search, 1 page read)"
    assert turn_event.usage is not None and turn_event.usage.web_search_requests == 1
    assert sum(1 for e in events if e.usage is not None) == len(result.calls) == 1  # each call reported once


def test_failed_search_and_page_read_are_warnings():
    failed = [search_item("q", status="failed"), open_item(SPEC_URL, status="failed")]
    _, events = run(FakeOpenAI(turn(*failed, report([]))))
    assert "Web search for “q” failed" in summaries(events, "warning")
    assert f"Couldn’t read {SPEC_URL}" in summaries(events, "warning")


def test_find_in_page_is_reported():
    events: list[LlmEvent] = []
    item = {"type": "web_search_call", "id": "f", "status": "completed",
            "action": {"type": "find_in_page", "url": SPEC_URL, "pattern": "Height"}}
    ItemReporter(Sources(), events.append)(item)
    assert summaries(events) == ["Looking for “Height” in maker.test"]


def test_an_item_that_cant_be_summarized_is_skipped():
    events: list[LlmEvent] = []
    ItemReporter(Sources(), events.append)({"type": "web_search_call", "action": {"type": "search", "sources": 5}})
    assert all(e.kind in ("tool_call", "warning") for e in events)


def test_several_queries_in_one_search_are_reported_together():
    events: list[LlmEvent] = []
    reporter = ItemReporter(Sources(), events.append)
    reporter({"type": "web_search_call", "status": "completed", "action": {"type": "search", "queries": ["ETD2 size", "ETD2 specs"]}})
    assert summaries(events) == ["Searching the web: “ETD2 size; ETD2 specs”"]
    assert reporter.searches == ["ETD2 size; ETD2 specs"]


def test_cited_urls_count_as_seen():
    sources = Sources()
    ItemReporter(sources, lambda e: None)(text_item("See the specs.", citations=[SPEC_URL]))
    assert sources.seen(SPEC_URL)


# --- the answer --------------------------------------------------------------------------------


def test_a_valid_report_is_found():
    result, _ = run(FakeOpenAI(turn(search(), open_item(SPEC_URL), report())))
    assert result.outcome == "found"
    assert [d.value_mm for d in result.candidates[0].dims] == [1200, 600, 1080]
    assert result.reason == "Found on the maker's page"
    assert result.usage["web_searches"] == 1 and result.usage["web_calls"] == 2
    assert result.usage["tool_calls"] == 1 and result.usage["llm_calls"] == 1
    assert result.usage["cost_usd"] > 0
    assert result.texts == {}  # web search keeps page text on OpenAI's side


def test_evidence_must_be_in_the_text_we_have():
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
    bad = report([{**CANDIDATE, "evidence": "Table top: 120 x 60 cm"}], call_id="call_bad")  # height not quoted
    fake = FakeOpenAI(turn(reasoning_item(), search(), bad), turn(report(call_id="call_good")))
    result, events = run(fake)
    assert result.outcome == "found" and len(result.calls) == 2
    first, second = fake.requests
    assert first["tools"] == second["tools"] and first["instructions"] == second["instructions"]
    assert second["input"][:1] == first["input"]  # append-only history
    assert [i.get("type") for i in second["input"][1:4]] == ["reasoning", "web_search_call", "function_call"]
    (feedback,) = outputs(second)
    assert feedback["call_id"] == "call_bad" and feedback["output"].startswith("Error: Your report was rejected")
    assert "not stated in the evidence quote" in feedback["output"]
    assert any(s.startswith(f"{AGENT}'s report failed validation") for s in summaries(events, "retry"))


def test_report_arguments_that_arent_json_are_reprompted():
    fake = FakeOpenAI(turn(call_item("{oops", name=TOOL_NAME, call_id="c")), turn(report([])))
    result, _ = run(fake)
    assert result.outcome == "none" and len(fake.requests) == 2
    assert "not valid JSON" in outputs(fake.requests[1])[0]["output"]


def test_two_invalid_reports_give_no_candidates():
    bad = {**CANDIDATE, "source_url": "https://invented.test/specs"}
    fake = FakeOpenAI(turn(report([bad], call_id="a")), turn(report([bad], call_id="b")))
    result, _ = run(fake)
    assert result.outcome == "none" and result.candidates == []
    assert "failed validation twice" in result.reason


def test_an_empty_report_means_nothing_found():
    result, _ = run(FakeOpenAI(turn(report([], summary="No source names model ETD2."))))
    assert result.outcome == "none" and result.reason == "No source names model ETD2."


def test_ending_without_a_report_is_nudged_once():
    fake = FakeOpenAI(turn(text_item("I couldn't find it.")), turn(text_item("Still nothing.")))
    result, _ = run(fake)
    assert result.outcome == "none" and len(fake.requests) == 2
    assert fake.requests[1]["input"][-1] == {"role": "user", "content": f"Call {TOOL_NAME} now with what you found (an empty list if nothing)."}
    assert result.reason == f"{AGENT} ended without reporting"


def test_reasoning_items_go_back_with_the_function_outputs():
    fake = FakeOpenAI(turn(reasoning_item("rs_a"), render_call()), turn(report([])))
    run(fake, render=render_ok)
    second = fake.requests[1]["input"]
    assert [i.get("type") or i.get("role") for i in second] == ["user", "reasoning", "function_call", "function_call_output"]
    assert second[1]["encrypted_content"] == "opaque"


def test_refusal_gives_no_candidates():
    result, _ = run(FakeOpenAI(turn(refusal_item())))
    assert result.outcome == "none" and "declined" in result.reason


def test_running_out_of_output_room_gives_no_candidates():
    result, _ = run(FakeOpenAI(response([text_item("")], model=SOL, status="incomplete", incomplete="max_output_tokens")))
    assert result.outcome == "none" and "output room" in result.reason


# --- render_page ------------------------------------------------------------------------------


def test_render_page_result_goes_back_and_can_be_cited():
    calls: list[str] = []

    async def render(url: str) -> RenderResult:
        calls.append(url)
        return rendered_page(url)

    store = {**CANDIDATE, "dims": [{"axis": "height", "value_mm": 1080}], "source_url": URL,
             "evidence": "Height: 108 cm", "method": "store_page"}
    fake = FakeOpenAI(turn(render_call()), turn(report([store])))
    result, events = run(fake, render=render)
    assert calls == [URL]
    (output,) = outputs(fake.requests[1])
    assert output["call_id"] == "call_render" and not output["output"].startswith("Error:")
    assert "Height: 108 cm" in output["output"]
    assert result.outcome == "found" and result.usage["tool_calls"] == 2
    assert result.texts[URL].endswith("Height: 108 cm")  # the rendered text goes to the verifier
    assert f"Opening the store's page in a browser: {URL}" in summaries(events, "tool_call")


def test_render_page_refuses_other_sites():
    async def render(url: str) -> RenderResult:
        raise AssertionError("must not open other sites")

    fake = FakeOpenAI(turn(render_call("https://evil.test/")), turn(report([])))
    run(fake, render=render)
    assert outputs(fake.requests[1])[0]["output"].startswith("Error: ")


# --- caps (plan 3.8) ------------------------------------------------------------------------


def test_a_cap_reached_before_the_start_makes_no_call():
    used = {**empty_usage(), "input_tokens": 70_000}
    fake = FakeOpenAI()
    result, events = run(fake, usage=used)
    assert fake.requests == [] and result.outcome == "cap"
    assert summaries(events, "warning") == [f"{AGENT} stopped: this scan reached its token limit"]


def test_token_cap_hit_mid_run_ends_with_no_candidates():
    fake = FakeOpenAI(turn(render_call(), input_tokens=61_000))
    result, _ = run(fake, render=render_ok)
    assert len(fake.requests) == 1
    assert result.outcome == "cap" and result.candidates == []


def test_tool_call_cap_ends_the_run():
    fake = FakeOpenAI(turn(render_call()))
    result, _ = run(fake, render=render_ok, caps=ScanCaps(max_tool_calls=1))
    assert result.outcome == "cap" and "tool call limit" in result.reason


def test_each_request_may_use_only_the_web_calls_left():
    fake = FakeOpenAI(turn(search(), open_item(SPEC_URL), render_call()), turn(report([])))
    run(fake, render=render_ok, caps=ScanCaps(web_max_calls=5))
    assert [r["max_tool_calls"] for r in fake.requests] == [5, 3]


def test_used_up_web_search_is_dropped_and_named_in_the_next_message():
    items = [search(item_id=f"ws_{i}") for i in range(3)]
    fake = FakeOpenAI(turn(*items, render_call()), turn(report([])))
    run(fake, render=render_ok, caps=ScanCaps(web_max_calls=3))
    second = fake.requests[1]
    assert WEB_SEARCH_TOOL not in second["tools"] and "max_tool_calls" not in second and "include" not in second
    assert second["input"][-1] == {"role": "user", "content": "No web_search calls are left for this product: report what you have."}


def test_no_web_search_when_the_scan_has_no_calls_left():
    used = {**empty_usage(), "web_calls": 6}
    fake = FakeOpenAI(turn(report([])))
    run(fake, usage=used)
    assert [t.get("name") for t in fake.requests[0]["tools"]] == [TOOL_NAME]


def test_timeout_ends_with_no_candidates():
    fake = FakeOpenAI(TimeoutError())
    result, _ = run(fake)
    assert result.outcome == "cap" and "ran out of time" in result.reason
    assert result.calls == []


def test_the_remaining_time_bounds_the_call():
    used = {**empty_usage(), "llm_ms": 59_990}

    class Hanging:
        def __init__(self) -> None:
            self.responses = self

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
    return await research_dimensions(LLM(client), request(usage=usage), events.append), events


def test_api_errors_end_with_no_candidates():
    error = APIStatusError("overloaded", response=httpx.Response(529, request=httpx.Request("POST", "https://x")), body=None)
    result, _ = run(FakeOpenAI(error))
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


def test_match_is_required_and_closed():
    no_match = {k: v for k, v in CANDIDATE.items() if k != "match"}
    with pytest.raises(ValueError, match="match"):
        parse_report({"candidates": [no_match], "summary": ""}, Sources({SPEC_URL: None}))
    with pytest.raises(ValueError, match="match"):
        parse_report({"candidates": [{**CANDIDATE, "match": "probably"}], "summary": ""}, Sources({SPEC_URL: None}))


# --- the cost cap --------------------------------------------------------------------------------


def test_cost_cap_reached_before_a_request_stops_with_its_message():
    fake = FakeOpenAI()
    result, events = run(fake, usage={**empty_usage(), "cost_usd": 0.10})
    assert fake.requests == [] and result.outcome == "cap"
    assert summaries(events, "warning") == ["Stopped: this scan's cost limit was reached"]


def test_cost_cap_counts_cache_reads_and_writes_mid_run():
    # Few uncached tokens, but a big cache write and read: $2.50/M × 20k + $0.10/M × 30k = $0.053
    expensive = turn(render_call(), input_tokens=50_010, output_tokens=10, cache_write_tokens=20_000, cached_tokens=30_000)
    fake = FakeOpenAI(expensive, turn(report([])))
    result, _ = run(fake, render=render_ok, caps=ScanCaps(max_cost_usd=0.05))
    assert len(fake.requests) == 1 and result.outcome == "cap"
    assert result.reason == "Stopped: this scan's cost limit was reached"
    assert result.usage["cost_usd"] == pytest.approx(0.053, abs=0.001)


# --- notes and earlier rounds ------------------------------------------------------------------


def test_a_long_note_is_cut_not_a_reason_to_reject():
    long_note = "Package size 45 x 24 x 56 cm left out. " * 10
    result, _ = run(FakeOpenAI(turn(search(), report([{**CANDIDATE, "note": long_note}]))))
    assert result.outcome == "found"
    note = result.candidates[0].note
    assert len(note) == 200 and note.endswith("…") and note.startswith("Package size 45 x 24 x 56 cm")


def test_the_run_logs_its_searches_reads_and_render():
    fake = FakeOpenAI(
        turn(search(query="Kingsmith ETD2 dimensions"), open_item(SPEC_URL)),
        turn(render_call()),
        turn(report()),
    )
    result, _ = run(fake, render=render_ok)
    assert result.log == {"searches": ["Kingsmith ETD2 dimensions"], "reads": [SPEC_URL], "rendered": True}


def test_merge_logs_keeps_each_search_and_read_once_in_order():
    first = {"searches": ["a", "b"], "reads": ["u1"], "rendered": False}
    second = {"searches": ["b", "c"], "reads": ["u1", "u2"], "rendered": True}
    assert merge_logs(None, first) == first
    assert merge_logs(first, second) == {"searches": ["a", "b", "c"], "reads": ["u1", "u2"], "rendered": True}


def test_later_rounds_are_told_what_earlier_rounds_did():
    earlier = {"searches": ["KikkaBoo Goya 3800171225526 dimensions"], "reads": [SPEC_URL], "rendered": False}
    text = user_message(request(round=2, feedback="Rejected width.", earlier=earlier), [REPORT_TOOL], web_calls=3)
    assert "- searched: “KikkaBoo Goya 3800171225526 dimensions”" in text
    assert f"- read: {SPEC_URL}" in text and "Don't repeat these searches and reads" in text
    assert "render_page" not in earlier_text(earlier)  # type: ignore[operator]
    assert earlier_text(None) is None
    assert earlier_text({"searches": [], "reads": [], "rendered": False}) is None
    assert "Earlier rounds" not in user_message(request(), [REPORT_TOOL], web_calls=3)


def test_render_page_is_not_offered_again_once_an_earlier_round_rendered():
    async def render(url: str) -> RenderResult:
        raise AssertionError("not called")

    earlier = {"searches": [], "reads": [], "rendered": True}
    fake = FakeOpenAI(turn(report([])))
    run(fake, render=render, round=2, earlier=earlier)
    assert "render_page" not in [t.get("name") for t in fake.requests[0]["tools"]]
    assert "rendered the store's page with render_page (not available again)" in fake.requests[0]["input"][0]["content"]
