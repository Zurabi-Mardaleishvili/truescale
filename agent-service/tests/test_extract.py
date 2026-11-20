"""Haiku extraction from page text, with the Anthropic client faked."""

import asyncio

import anthropic
import httpx
import pytest
from pydantic import ValidationError

from app.config import ModelPrice
from app.llm.claude import HAIKU, Claude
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
from tests.claude_fakes import FakeAnthropic, message, tool_call

PRICES = {HAIKU: ModelPrice(input=0.1, output=0.5, cache_write_5m=0.125, cache_write_1h=0.2, cache_read=0.01)}
PAGE = "Wardrobe IS0012\nსიმაღლე: 170 სმ\nსიგანე: 60 სმ\nსიღრმე: 42.5 სმ\nWeight: 40 kg"


def dim(axis: str, value: float, unit: str, evidence: str, packed: bool = False) -> dict:
    return {"axis": axis, "value": value, "unit": unit, "evidence": evidence, "packed": packed}


GOOD = {"dimensions": [
    dim("height", 170, "cm", "სიმაღლე: 170 სმ"),
    dim("width", 60, "cm", "სიგანე: 60 სმ"),
    dim("depth", 42.5, "cm", "სიღრმე: 42.5  სმ"),  # whitespace differences are fine
]}


def run(fake: FakeAnthropic, text: str = PAGE, timeout_s: float = 60.0):
    return asyncio.run(extract_dimensions(Claude(fake, prices=PRICES), text, timeout_s))


# --- the schema --------------------------------------------------------------------------------


def test_tool_schema_matches_the_pydantic_model():
    item = TOOL["input_schema"]["properties"]["dimensions"]["items"]
    assert set(item["required"]) == set(item["properties"]) == set(FoundDimension.model_fields)
    assert set(TOOL["input_schema"]["required"]) == set(DimensionReport.model_fields)
    assert TOOL["strict"] is True
    assert item["additionalProperties"] is False and TOOL["input_schema"]["additionalProperties"] is False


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
    fake = FakeAnthropic(tool_call(GOOD, input_tokens=800, output_tokens=90, cache_read_input_tokens=600))
    result = run(fake)
    assert [(d.axis, d.value_mm, d.field) for d in result.dimensions] == [
        ("height", 1700.0, "page text"), ("width", 600.0, "page text"), ("depth", 425.0, "page text"),
    ]
    (request,) = fake.requests
    assert request["model"] == HAIKU
    assert request["tools"] == [TOOL] and request["tool_choice"] == TOOL_CHOICE
    assert request["system"][0]["text"] == SYSTEM_PROMPT and request["system"][0]["cache_control"]
    assert request["messages"] == [{"role": "user", "content": f"<page_text>\n{PAGE}\n</page_text>"}]
    (call,) = result.calls
    assert (call.input_tokens, call.cache_read_tokens, call.output_tokens) == (800, 600, 90)
    (event,) = result.events
    assert (event.kind, event.usage) == ("tool_result", call)
    assert event.summary == "AI page reader (Haiku) found 3 dimension values in the page text"


def test_empty_answer_is_valid():
    result = run(FakeAnthropic(tool_call({"dimensions": []})))
    assert result.dimensions == []
    assert len(result.calls) == 1
    assert result.events[0].summary == "AI page reader (Haiku) found no dimensions in the page text"


def test_invalid_answer_is_reprompted_once_with_the_error():
    invented = {"dimensions": [dim("height", 180, "cm", "height: 180 cm")]}
    fake = FakeAnthropic(tool_call(invented, block_id="toolu_A"), tool_call(GOOD, block_id="toolu_B"))
    result = run(fake)
    assert len(result.dimensions) == 3
    assert len(result.calls) == 2
    first, second = fake.requests
    assert first["system"] == second["system"] and first["tools"] == second["tools"]  # same cached prefix
    user, assistant, feedback = second["messages"]
    assert user == first["messages"][0]
    assert assistant["role"] == "assistant" and assistant["content"][0].id == "toolu_A"  # echoed unchanged
    (result_block,) = feedback["content"]
    assert result_block["type"] == "tool_result" and result_block["tool_use_id"] == "toolu_A"
    assert result_block["is_error"] is True
    assert "not in the page text" in result_block["content"]
    assert [e.kind for e in result.events] == ["retry", "tool_result"]
    assert [e.usage for e in result.events] == result.calls  # each call reported once


def test_second_invalid_answer_gives_up():
    invented = {"dimensions": [dim("height", 180, "cm", "height: 180 cm")]}
    fake = FakeAnthropic(tool_call(invented), tool_call(invented))
    result = run(fake)
    assert result.dimensions == []
    assert len(fake.requests) == 2  # never a third call
    assert [e.kind for e in result.events] == ["retry", "warning"]
    assert "second answer failed validation" in result.events[1].summary


def test_answer_without_the_tool_is_reprompted_as_text():
    fake = FakeAnthropic(message([{"type": "text", "text": "No sizes."}], stop_reason="end_turn"), tool_call(GOOD))
    result = run(fake)
    assert len(result.dimensions) == 3
    feedback = fake.requests[1]["messages"][2]
    assert feedback["role"] == "user" and f"no {TOOL_NAME} call" in feedback["content"]


def test_refusal_is_not_retried():
    fake = FakeAnthropic(message([], stop_reason="refusal"))
    result = run(fake)
    assert result.dimensions == [] and len(result.calls) == 1
    assert result.events[0].summary == "AI page reader (Haiku) declined to read this page"
    assert result.events[0].usage == result.calls[0]


def test_api_error_means_no_dimensions():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    error = anthropic.APIConnectionError(request=request)
    result = run(FakeAnthropic(error))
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
        messages = SlowSecond()

    result = asyncio.run(extract_dimensions(Claude(Client(), prices=PRICES), PAGE, timeout_s=0.2))
    assert result.dimensions == [] and len(result.calls) == 1
    assert [e.kind for e in result.events] == ["retry", "warning"]
    assert "ran out of time" in result.events[1].summary
