"""The OpenAI client wrapper, usage and cost estimates, with the SDK faked."""

import asyncio
from types import SimpleNamespace

import pytest

from app.config import MODEL_PRICES, ModelPrice
from app.llm.client import (
    AGENT,
    CHEAP,
    LLM,
    LUNA,
    SOL,
    CallUsage,
    ModelProfile,
    UsageTracker,
    call_usage,
    estimate_cost,
    function_output,
    function_tool,
    json_format,
    usage_line,
)
from tests.llm_fakes import (
    FakeOpenAI,
    call_item,
    open_item,
    reasoning_item,
    refusal_item,
    response,
    search_item,
    text_item,
    text_reply,
)

PRICES = {LUNA: ModelPrice(input=1.0, output=5.0, cache_write=1.25, cache_read=0.1)}
EMPTY_SCHEMA = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}


def test_only_the_two_app_models_have_prices():
    assert set(MODEL_PRICES) == {LUNA, SOL} == {"gpt-6-luna", "gpt-6.1-sol"}
    assert {CHEAP.model, AGENT.model} == {LUNA, SOL}
    for price in MODEL_PRICES.values():
        assert min(price.input, price.output, price.cache_read, price.cache_write) > 0  # 0 would switch the budget off


def test_cost_counts_every_token_kind_and_billed_searches():
    usage = CallUsage(LUNA, input_tokens=1_000_000, output_tokens=200_000, cache_write_tokens=400_000,
                      cache_read_tokens=2_000_000, web_search_requests=3, web_calls=5)
    # 1.0 + 1.0 + 0.5 + 0.2 for tokens, plus 3 billed searches at $10 per 1,000 (page opens aren't billed)
    assert estimate_cost(usage, PRICES, search_per_1k=10.0) == pytest.approx(2.7 + 0.03)


def test_cost_of_an_unknown_model_is_an_error():
    with pytest.raises(KeyError):
        estimate_cost(CallUsage("gpt-other"), PRICES)


def test_call_usage_splits_input_into_uncached_written_and_read():
    reply = response([search_item("q"), open_item("https://a.test/p"), search_item("r", item_id="ws_3")],
                     input_tokens=1250, output_tokens=20, cached_tokens=900, cache_write_tokens=300)
    usage = call_usage(LUNA, reply, duration_ms=1234, prices=PRICES)
    assert (usage.input_tokens, usage.cache_write_tokens, usage.cache_read_tokens) == (50, 300, 900)
    assert usage.prompt_tokens == 1250 and usage.output_tokens == 20
    assert (usage.web_search_requests, usage.web_calls) == (2, 3)  # only searches are billed
    assert usage.duration_ms == 1234
    assert usage.cost_usd == pytest.approx(estimate_cost(usage, PRICES))


def test_call_usage_prefers_the_responses_own_search_count():
    reply = response([search_item("q")])
    tool_usage = SimpleNamespace(web_search=SimpleNamespace(num_requests=4))
    reply = reply.model_copy(update={"tool_usage": tool_usage})
    assert call_usage(LUNA, reply, prices=PRICES).web_search_requests == 4


def test_call_usage_without_cache_or_web_search():
    usage = call_usage(LUNA, text_reply("x"), prices=PRICES)
    assert usage.cache_read_tokens == usage.cache_write_tokens == usage.web_search_requests == usage.web_calls == 0
    assert usage.input_tokens == 1000


def test_tracker_sums_calls():
    tracker = UsageTracker()
    assert tracker.total() == CallUsage("")
    tracker.record(CallUsage(LUNA, input_tokens=10, output_tokens=1, cost_usd=0.5, web_calls=1))
    tracker.record(CallUsage(SOL, input_tokens=20, cache_read_tokens=5, cost_usd=0.25, duration_ms=7))
    total = tracker.total()
    assert total.model == f"{LUNA},{SOL}"
    assert (total.input_tokens, total.output_tokens, total.cache_read_tokens) == (30, 1, 5)
    assert total.cost_usd == pytest.approx(0.75)
    assert (total.web_calls, total.duration_ms) == (1, 7)
    assert "~$0.750000" in usage_line(total)


def test_helpers_build_strict_tools_and_formats():
    assert function_tool("t", "d", EMPTY_SCHEMA) == {
        "type": "function", "name": "t", "description": "d", "parameters": EMPTY_SCHEMA, "strict": True,
    }
    assert json_format("answer", EMPTY_SCHEMA) == {
        "type": "json_schema", "name": "answer", "schema": EMPTY_SCHEMA, "strict": True,
    }
    assert function_output("call_1", "ok") == {"type": "function_call_output", "call_id": "call_1", "output": "ok"}


def test_create_sends_the_profile_and_reports_usage():
    fake = FakeOpenAI(response([text_item("hi")], output_tokens=7))
    seen: list[CallUsage] = []
    llm = LLM(fake, on_usage=[seen.append], prices=PRICES)
    tools = [function_tool("t", "d", EMPTY_SCHEMA)]
    reply = asyncio.run(llm.create(
        CHEAP, [{"role": "user", "content": "x"}], instructions="rules", tools=tools, tool_choice="auto"
    ))
    (request,) = fake.requests
    assert request == {
        "model": LUNA, "max_output_tokens": CHEAP.max_tokens, "store": False,
        "input": [{"role": "user", "content": "x"}], "instructions": "rules", "tools": tools, "tool_choice": "auto",
    }
    assert "temperature" not in request  # reasoning models reject it
    assert seen == [reply.usage]
    assert reply.usage.output_tokens == 7
    assert (reply.text, reply.stop) == ("hi", "end")


def test_create_sends_effort_and_format_only_when_set():
    fake = FakeOpenAI(text_reply("{}"), text_reply("{}"))
    llm = LLM(fake, prices=PRICES)
    asyncio.run(llm.create(CHEAP, []))
    fmt = json_format("a", EMPTY_SCHEMA)
    asyncio.run(llm.create(ModelProfile(LUNA, 100, effort="low"), [], output_format=fmt))
    assert not {"reasoning", "instructions", "text"} & set(fake.requests[0])
    assert fake.requests[1]["reasoning"] == {"effort": "low"}
    assert fake.requests[1]["text"] == {"format": fmt}


def test_create_times_out_and_reports_nothing():
    class Slow:
        async def create(self, **params):
            await asyncio.sleep(5)

    class SlowClient:
        responses = Slow()

    seen: list[CallUsage] = []
    llm = LLM(SlowClient(), on_usage=[seen.append], prices=PRICES)
    with pytest.raises(TimeoutError):
        asyncio.run(llm.create(CHEAP, [], timeout_s=0.01))
    assert seen == []


# --- the reply -------------------------------------------------------------------------------------


def reply_of(*output, **kw):
    return asyncio.run(LLM(FakeOpenAI(response(list(output), **kw)), prices=PRICES).create(CHEAP, []))


def test_reply_reads_function_calls_with_parsed_arguments():
    reply = reply_of(reasoning_item(), call_item({"a": 1}, name="t", call_id="c1"), call_item("{not json", name="u", call_id="c2"))
    assert reply.stop == "tool_use"
    assert [(c.call_id, c.name, c.arguments) for c in reply.tool_calls] == [("c1", "t", {"a": 1}), ("c2", "u", None)]


def test_reply_stop_reasons():
    assert reply_of(refusal_item()).stop == "refusal"
    assert reply_of(text_item("{"), status="incomplete", incomplete="max_output_tokens").stop == "max_tokens"
    assert reply_of(text_item(""), status="incomplete", incomplete="content_filter").stop == "refusal"
    assert reply_of(text_item("done")).stop == "end"


def test_reply_items_can_be_sent_back_as_input():
    reply = reply_of(reasoning_item(), call_item({"a": 1}, name="t", call_id="c1"))
    items = reply.items()
    assert [i["type"] for i in items] == ["reasoning", "function_call"]
    assert items[0]["encrypted_content"] == "opaque"  # store=false: the reasoning goes back with the call
    assert items[1]["call_id"] == "c1"


# --- streaming -------------------------------------------------------------------------------------


def test_stream_reports_each_item_and_the_usage():
    reply = response([search_item("q", ["https://a.test"]), text_item("b")], model=SOL)
    fake = FakeOpenAI(reply)
    seen, items = [], []
    llm = LLM(fake, on_usage=[seen.append])
    result = asyncio.run(llm.stream(
        AGENT, [{"role": "user", "content": "hi"}], instructions="s", on_item=items.append,
        max_tool_calls=4, include=["web_search_call.action.sources"],
    ))
    assert [i.type for i in items] == ["web_search_call", "message"]
    assert result.response is reply and seen == [result.usage]
    sent = fake.requests[0]
    assert sent["model"] == SOL and sent["reasoning"] == {"effort": "medium"} and sent["store"] is False
    assert sent["max_tool_calls"] == 4 and sent["include"] == ["web_search_call.action.sources"]
    assert "tool_choice" not in sent


def test_stream_without_web_limits_sends_none():
    fake = FakeOpenAI(response([text_item("a")], model=SOL))
    asyncio.run(LLM(fake).stream(AGENT, [{"role": "user", "content": "hi"}]))
    assert "max_tool_calls" not in fake.requests[0] and "include" not in fake.requests[0]
