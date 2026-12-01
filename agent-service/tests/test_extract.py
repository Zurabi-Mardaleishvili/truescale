"""Luna extraction from page text, with the OpenAI client faked."""

import asyncio

import httpx
import openai
import pytest
from pydantic import ValidationError

from app.config import ModelPrice
from app.llm.client import LUNA, LLM
from app.llm.extract import (
    MAX_LLM_CHARS,
    SYSTEM_PROMPT,
    TOOL,
    TOOL_CHOICE,
    TOOL_NAME,
    DimensionReport,
    FoundDimension,
    parse_report,
    trim_for_llm,
    extract_dimensions,
)
from tests.llm_fakes import FakeOpenAI, refusal_item, response, text_item, tool_call

PRICES = {LUNA: ModelPrice(input=0.1, output=0.5, cache_write=0.125, cache_read=0.01)}
PAGE = "Wardrobe IS0012\nსიმაღლე: 170 სმ\nსიგანე: 60 სმ\nსიღრმე: 42.5 სმ\nWeight: 40 kg"


def dim(axis: str, value: float, unit: str, evidence: str, packed: bool = False) -> dict:
    return {"axis": axis, "value": value, "unit": unit, "evidence": evidence, "packed": packed}


GOOD = {"dimensions": [
    dim("height", 170, "cm", "სიმაღლე: 170 სმ"),
    dim("width", 60, "cm", "სიგანე: 60 სმ"),
    dim("depth", 42.5, "cm", "სიღრმე: 42.5  სმ"),  # whitespace differences are fine
]}


def run(fake: FakeOpenAI, text: str = PAGE, timeout_s: float = 60.0):
    return asyncio.run(extract_dimensions(LLM(fake, prices=PRICES), text, timeout_s))


# --- the schema --------------------------------------------------------------------------------


def test_tool_schema_matches_the_pydantic_model():
    item = TOOL["parameters"]["properties"]["dimensions"]["items"]
    assert set(item["required"]) == set(item["properties"]) == set(FoundDimension.model_fields)
    assert set(TOOL["parameters"]["required"]) == set(DimensionReport.model_fields)
    assert TOOL["strict"] is True and TOOL["type"] == "function"
    assert item["additionalProperties"] is False and TOOL["parameters"]["additionalProperties"] is False


def test_report_converts_to_millimetres():
    report = parse_report({"dimensions": [dim("diameter", 0.5, "m", "Ø 0.5 m"), dim("height", 30, "in", '30 in', True)]}, "Ø 0.5 m, 30 in")
    first, second = report.to_dimensions()
    assert (first.axis, first.value_mm, first.syntax, first.raw) == ("diameter", 500.0, "llm", "Ø 0.5 m")
    assert (second.value_mm, second.packed) == (762.0, True)


@pytest.mark.parametrize("bad, message_part", [
    ({"dimensions": [dim("height", 170, "cm", "height: 180 cm")]}, "not in the page text"),
    ({"dimensions": [dim("height", -1, "cm", "სიმაღლე: 170 სმ")]}, "greater than 0"),
    ({"dimensions": [dim("height", 80, "m", "სიმაღლე: 170 სმ")]}, "over 50 m"),
    ({"dimensions": [dim("weight", 40, "kg", "Weight: 40 kg")]}, "Input should be"),
    ({"dimensions": [], "notes": "x"}, "Extra inputs"),
])
def test_report_rejects(bad, message_part):
    with pytest.raises(ValidationError, match=message_part):
        parse_report(bad, PAGE)


# --- trimming ------------------------------------------------------------------------------------


def test_short_text_is_kept_whole():
    assert trim_for_llm(PAGE) == PAGE


def test_long_text_keeps_the_title_and_size_lines():
    filler = [f"Reviews line {i} about delivery and colour" for i in range(2000)]
    lines = ["Sofa Nordic", *filler[:1000], "Width: 210 cm", *filler[1000:], "Высота 85 см"]
    trimmed = trim_for_llm("\n".join(lines))
    assert len(trimmed) <= MAX_LLM_CHARS
    assert trimmed.startswith("Sofa Nordic")
    assert "Width: 210 cm" in trimmed and "Высота 85 см" in trimmed
    assert "…" in trimmed
    assert "Reviews line 1500" not in trimmed


def test_labels_and_values_on_separate_lines_are_kept_together():
    filler = [f"Reviews line {i} about delivery and colour" for i in range(400)]
    lines = ["Desk Nova", *filler[:200], "Specifications", "Width", "140", "Depth", "70", *filler[200:]]
    trimmed = trim_for_llm("\n".join(lines), max_chars=2_000)
    assert "Width\n140\nDepth\n70" in trimmed


def test_spare_budget_is_filled_from_the_start_of_the_page():
    filler = [f"Reviews line {i} about delivery and colour" for i in range(2000)]
    lines = ["Lamp Arc", *filler[:1000], "Height: 180 cm", *filler[1000:]]
    trimmed = trim_for_llm("\n".join(lines))
    assert MAX_LLM_CHARS * 0.9 < len(trimmed) <= MAX_LLM_CHARS
    assert "Height: 180 cm" in trimmed
    assert "Reviews line 100 " in trimmed  # early lines fill the rest, in page order
    assert trimmed.index("Reviews line 100 ") < trimmed.index("Height: 180 cm")


def test_long_text_without_sizes_keeps_its_start():
    text = "word " * 5000
    assert trim_for_llm(text) == text[:MAX_LLM_CHARS]


# --- the calls -----------------------------------------------------------------------------------


def test_valid_answer_in_one_call():
    fake = FakeOpenAI(tool_call(GOOD, input_tokens=1400, output_tokens=90, cached_tokens=600))
    result = run(fake)
    assert [(d.axis, d.value_mm, d.field) for d in result.dimensions] == [
        ("height", 1700.0, "page text"), ("width", 600.0, "page text"), ("depth", 425.0, "page text"),
    ]
    (request,) = fake.requests
    assert request["model"] == LUNA
    assert request["tools"] == [TOOL] and request["tool_choice"] == TOOL_CHOICE == {"type": "function", "name": TOOL_NAME}
    assert request["instructions"] == SYSTEM_PROMPT
    assert request["input"] == [{"role": "user", "content": f"<page_text>\n{PAGE}\n</page_text>"}]
    (call,) = result.calls
    assert (call.input_tokens, call.cache_read_tokens, call.output_tokens) == (800, 600, 90)
    (event,) = result.events
    assert (event.kind, event.usage) == ("tool_result", call)
    assert event.summary == "AI page reader (Luna) found 3 dimension values in the page text"


def test_empty_answer_is_valid():
    result = run(FakeOpenAI(tool_call({"dimensions": []})))
    assert result.dimensions == []
    assert len(result.calls) == 1
    assert result.events[0].summary == "AI page reader (Luna) found no dimensions in the page text"


def test_invalid_answer_is_reprompted_once_with_the_error():
    invented = {"dimensions": [dim("height", 180, "cm", "height: 180 cm")]}
    fake = FakeOpenAI(tool_call(invented, call_id="call_A"), tool_call(GOOD, call_id="call_B"))
    result = run(fake)
    assert len(result.dimensions) == 3
    assert len(result.calls) == 2
    first, second = fake.requests
    assert first["instructions"] == second["instructions"] and first["tools"] == second["tools"]  # same cached prefix
    user, call, feedback = second["input"]
    assert user == first["input"][0]
    assert call["type"] == "function_call" and call["call_id"] == "call_A"  # the first answer, sent back
    assert feedback["type"] == "function_call_output" and feedback["call_id"] == "call_A"
    assert feedback["output"].startswith("Error: ") and "not in the page text" in feedback["output"]
    assert [e.kind for e in result.events] == ["retry", "tool_result"]
    assert [e.usage for e in result.events] == result.calls  # each call reported once


def test_second_invalid_answer_gives_up():
    invented = {"dimensions": [dim("height", 180, "cm", "height: 180 cm")]}
    fake = FakeOpenAI(tool_call(invented), tool_call(invented))
    result = run(fake)
    assert result.dimensions == []
    assert len(fake.requests) == 2  # never a third call
    assert [e.kind for e in result.events] == ["retry", "warning"]
    assert "second answer failed validation" in result.events[1].summary


def test_answer_without_the_tool_is_reprompted_as_text():
    fake = FakeOpenAI(response([text_item("No sizes.")]), tool_call(GOOD))
    result = run(fake)
    assert len(result.dimensions) == 3
    feedback = fake.requests[1]["input"][2]
    assert feedback["role"] == "user" and f"no {TOOL_NAME} call" in feedback["content"]


def test_refusal_is_not_retried():
    fake = FakeOpenAI(response([refusal_item()]))
    result = run(fake)
    assert result.dimensions == [] and len(result.calls) == 1
    assert result.events[0].summary == "AI page reader (Luna) declined to read this page"
    assert result.events[0].usage == result.calls[0]


def test_api_error_means_no_dimensions():
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    error = openai.APIConnectionError(request=request)
    result = run(FakeOpenAI(error))
    assert result.dimensions == [] and result.calls == []
    assert result.events[0].kind == "warning"
    assert "unavailable (APIConnectionError)" in result.events[0].summary


def test_time_limit_covers_both_calls():
    class SlowSecond:
        def __init__(self):
            self.calls = 0

        async def create(self, **params):
            self.calls += 1
            if self.calls == 2:
                await asyncio.sleep(5)
            return tool_call({"dimensions": [dim("height", 1, "cm", "not on the page")]})

    class Client:
        responses = SlowSecond()

    result = asyncio.run(extract_dimensions(LLM(Client(), prices=PRICES), PAGE, timeout_s=0.2))
    assert result.dimensions == [] and len(result.calls) == 1
    assert [e.kind for e in result.events] == ["retry", "warning"]
    assert "ran out of time" in result.events[1].summary


# --- a range split into two values (rehearsal, 2026-12-02) ------------------------------------------

DESK_PAGE = "Kingsmith ETD2\nსიმაღლის რეგულირება: Mechanical 72 - 108 cm\nმაქსიმალური დატვირთვის წონა: 12 kg"
DESK_RANGE = "სიმაღლის რეგულირება: Mechanical 72 - 108 cm"


def test_a_range_split_into_two_values_keeps_its_larger_end():
    # The prompt asks for the larger number of a range; Luna sent both ends with the same quote.
    report = parse_report({"dimensions": [dim("height", 72, "cm", DESK_RANGE), dim("height", 108, "cm", DESK_RANGE)]}, DESK_PAGE)
    (height,) = report.to_dimensions()
    assert (height.axis, height.value_mm, height.min_mm) == ("height", 1080.0, 720.0)
    assert height.raw == DESK_RANGE


def test_the_live_desk_answer_gives_the_full_height():
    split = {"dimensions": [dim("height", 72, "cm", DESK_RANGE), dim("height", 108, "cm", DESK_RANGE)]}
    result = run(FakeOpenAI(tool_call(split)), DESK_PAGE)
    assert [(d.axis, d.value_mm) for d in result.dimensions] == [("height", 1080.0)]
    assert result.events[-1].summary == "AI page reader (Luna) found 1 dimension value in the page text"


def test_values_from_different_quotes_are_all_kept():
    page = "Height: 75 cm\nPackage height: 12 cm\nHeight with lid: 80 cm"
    report = parse_report({"dimensions": [
        dim("height", 75, "cm", "Height: 75 cm"),
        dim("height", 12, "cm", "Package height: 12 cm", packed=True),
        dim("height", 80, "cm", "Height with lid: 80 cm"),
    ]}, page)
    assert [(d.value_mm, d.packed, d.min_mm) for d in report.to_dimensions()] == [(750.0, False, None), (120.0, True, None), (800.0, False, None)]
