"""Claude clients, usage and cost estimates, with the Anthropic client faked."""

import asyncio

import pytest

from app.config import MODEL_PRICES, ModelPrice
from app.llm.claude import (
    AGENT,
    CHEAP,
    HAIKU,
    SONNET,
    CallUsage,
    Claude,
    ModelProfile,
    UsageTracker,
    cached_system,
    call_usage,
    estimate_cost,
    usage_line,
)
from tests.claude_fakes import FakeAnthropic, message

PRICES = {HAIKU: ModelPrice(input=1.0, output=5.0, cache_write_5m=1.25, cache_write_1h=2.0, cache_read=0.1)}


def test_only_the_two_app_models_have_prices():
    assert set(MODEL_PRICES) == {HAIKU, SONNET}
    assert {CHEAP.model, AGENT.model} == {HAIKU, SONNET}
    for price in MODEL_PRICES.values():
        assert min(price.input, price.output, price.cache_read) > 0  # 0 would switch the budget off


def test_cost_counts_every_token_kind_and_web_searches():
    usage = CallUsage(
        HAIKU, input_tokens=1_000_000, output_tokens=200_000, cache_write_5m_tokens=400_000,
        cache_write_1h_tokens=100_000, cache_read_tokens=2_000_000, web_search_requests=3,
    )
    # 1.0 + 1.0 + 0.5 + 0.2 + 0.2 tokens, plus 3 searches at $10 per 1,000
    assert estimate_cost(usage, PRICES, search_per_1k=10.0) == pytest.approx(2.9 + 0.03)


def test_cost_of_an_unknown_model_is_an_error():
    with pytest.raises(KeyError):
        estimate_cost(CallUsage("claude-other"), PRICES)


def test_call_usage_reads_cache_and_server_tool_counts():
    reply = message([], stop_reason="end_turn", input_tokens=50, output_tokens=20, cache_read_input_tokens=900,
                    cache_creation_input_tokens=300, server_tool_use={"web_search_requests": 2, "web_fetch_requests": 1})
    usage = call_usage(HAIKU, reply.usage, duration_ms=1234, prices=PRICES)
    assert (usage.input_tokens, usage.output_tokens, usage.cache_read_tokens) == (50, 20, 900)
    assert (usage.cache_write_5m_tokens, usage.cache_write_1h_tokens) == (300, 0)  # no breakdown: 5-minute
    assert (usage.web_search_requests, usage.web_fetch_requests) == (2, 1)
    assert usage.prompt_tokens == 1250
    assert usage.duration_ms == 1234
    assert usage.cost_usd == pytest.approx(estimate_cost(usage, PRICES))


def test_call_usage_uses_the_cache_ttl_breakdown():
    reply = message([], cache_creation_input_tokens=300,
                    cache_creation={"ephemeral_5m_input_tokens": 100, "ephemeral_1h_input_tokens": 200})
    usage = call_usage(HAIKU, reply.usage, prices=PRICES)
    assert (usage.cache_write_5m_tokens, usage.cache_write_1h_tokens) == (100, 200)


def test_call_usage_without_cache_or_server_tools():
    usage = call_usage(HAIKU, message([]).usage, prices=PRICES)
    assert usage.cache_read_tokens == usage.cache_write_tokens == usage.web_search_requests == 0


def test_tracker_sums_calls():
    tracker = UsageTracker()
    assert tracker.total() == CallUsage("")
    tracker.record(CallUsage(HAIKU, input_tokens=10, output_tokens=1, cost_usd=0.5, web_fetch_requests=1))
    tracker.record(CallUsage(SONNET, input_tokens=20, cache_read_tokens=5, cost_usd=0.25, duration_ms=7))
    total = tracker.total()
    assert total.model == f"{HAIKU},{SONNET}"
    assert (total.input_tokens, total.output_tokens, total.cache_read_tokens) == (30, 1, 5)
    assert total.cost_usd == pytest.approx(0.75)
    assert (total.web_fetch_requests, total.duration_ms) == (1, 7)
    assert "~$0.750000" in usage_line(total)


def test_system_prompt_gets_a_cache_breakpoint():
    assert cached_system("rules") == [{"type": "text", "text": "rules", "cache_control": {"type": "ephemeral"}}]


def test_create_sends_the_profile_and_reports_usage():
    fake = FakeAnthropic(message([{"type": "text", "text": "hi"}], stop_reason="end_turn", output_tokens=7))
    seen: list[CallUsage] = []
    claude = Claude(fake, on_usage=[seen.append], prices=PRICES)
    tools = [{"name": "t", "input_schema": {"type": "object"}}]
    reply = asyncio.run(claude.create(
        CHEAP, [{"role": "user", "content": "x"}], system="rules", tools=tools, tool_choice={"type": "auto"}
    ))
    (request,) = fake.requests
    assert request == {
        "model": HAIKU, "max_tokens": CHEAP.max_tokens, "messages": [{"role": "user", "content": "x"}],
        "system": cached_system("rules"), "tools": tools, "tool_choice": {"type": "auto"},
    }
    assert "temperature" not in request  # Haiku 5.5 and Sonnet 5.5 reject non-default sampling
    assert seen == [reply.usage]
    assert reply.usage.output_tokens == 7
    assert reply.message.content[0].text == "hi"  # type: ignore[union-attr]


def test_create_sends_effort_only_when_set():
    fake = FakeAnthropic(message([]), message([]))
    claude = Claude(fake, prices=PRICES)
    asyncio.run(claude.create(CHEAP, []))
    asyncio.run(claude.create(ModelProfile(HAIKU, 100, effort="low"), []))
    assert "output_config" not in fake.requests[0] and "system" not in fake.requests[0]
    assert fake.requests[1]["output_config"] == {"effort": "low"}


def test_create_times_out_and_reports_nothing():
    class Slow:
        async def create(self, **params):
            await asyncio.sleep(5)

    class SlowClient:
        messages = Slow()

    seen: list[CallUsage] = []
    claude = Claude(SlowClient(), on_usage=[seen.append], prices=PRICES)
    with pytest.raises(TimeoutError):
        asyncio.run(claude.create(CHEAP, [], timeout_s=0.01))
    assert seen == []


def test_stream_reports_each_block_and_the_usage():
    reply = message([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}], stop_reason="end_turn", model=SONNET)
    fake = FakeAnthropic(reply)
    seen, blocks = [], []
    claude = Claude(fake, on_usage=[seen.append])
    result = asyncio.run(claude.stream(AGENT, [{"role": "user", "content": "hi"}], system="s", on_block=blocks.append, cache_messages=True))
    assert [b.text for b in blocks] == ["a", "b"]
    assert result.message is reply and seen == [result.usage]
    sent = fake.requests[0]
    assert sent["model"] == SONNET and sent["output_config"] == {"effort": "medium"}
    assert sent["cache_control"] == {"type": "ephemeral"} and "tool_choice" not in sent


def test_stream_without_message_caching_sends_no_top_level_breakpoint():
    fake = FakeAnthropic(message([{"type": "text", "text": "a"}], stop_reason="end_turn", model=SONNET))
    asyncio.run(Claude(fake).stream(AGENT, [{"role": "user", "content": "hi"}]))
    assert "cache_control" not in fake.requests[0]
