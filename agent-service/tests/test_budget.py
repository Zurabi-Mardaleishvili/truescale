"""Per-scan caps and the daily budget."""

import asyncio
from datetime import date

import pytest

from app.budget.daily import BUDGET_SUMMARIES, BudgetCheck, DailyBudget
from app.budget.scan import (
    WEB_SEARCH_TOOL,
    ScanCaps,
    add_calls,
    cap_reached,
    capped_tokens,
    current_usage,
    empty_usage,
    remaining_s,
    web_calls_left,
    web_tools,
)
from app.llm.client import CallUsage
from tests.fakes import MemoryStore

DAY = date(2026, 11, 28)
CAPS = ScanCaps(max_tool_calls=4, web_max_calls=5, time_limit_s=60, max_tokens=10_000)


def call(prompt: int = 1000, output: int = 100, cost: float = 0.01, ms: int = 2000, **kw) -> CallUsage:
    return CallUsage("gpt-6.1-sol", input_tokens=prompt, output_tokens=output, cost_usd=cost, duration_ms=ms, **kw)


# --- per-scan caps -------------------------------------------------------------------------------


def test_add_calls_sums_tokens_cost_time_and_tools():
    usage = add_calls(empty_usage(), [call(cache_read_tokens=500, web_search_requests=2, web_calls=3), call(web_calls=1)], tool_calls=3)
    assert usage == {
        "llm_calls": 2, "input_tokens": 2500, "cache_read_tokens": 500, "output_tokens": 200, "cost_usd": 0.02,
        "llm_ms": 4000, "tool_calls": 3, "web_searches": 2, "web_calls": 4,
    }


def test_add_calls_does_not_change_its_input():
    usage = empty_usage()
    add_calls(usage, [call()])
    assert usage == empty_usage()


def test_current_usage_defaults_to_zero():
    assert current_usage({}) == empty_usage()
    assert current_usage({"usage": {**empty_usage(), "llm_calls": 2}})["llm_calls"] == 2


def test_caps():
    assert cap_reached(empty_usage(), CAPS) is None
    assert cap_reached(add_calls(empty_usage(), [call(prompt=9000, output=1000)]), CAPS) == "token"
    # cache reads don't count toward the token cap (they do toward the cost cap)
    cached = add_calls(empty_usage(), [call(prompt=100, output=100, cache_read_tokens=60_000, cache_write_tokens=500)])
    assert cached["input_tokens"] == 60_600 and capped_tokens(cached) == 700
    assert cap_reached(cached, CAPS) is None
    written = add_calls(empty_usage(), [call(prompt=100, output=100, cache_write_tokens=9_800)])
    assert capped_tokens(written) == 10_000 and cap_reached(written, CAPS) == "token"  # cache writes count
    assert cap_reached(add_calls(empty_usage(), [call(ms=60_000)]), CAPS) == "time"
    assert cap_reached(add_calls(empty_usage(), [], tool_calls=4), CAPS) == "tool call"


def test_remaining_time():
    assert remaining_s(empty_usage(), CAPS) == 60
    assert remaining_s(add_calls(empty_usage(), [call(ms=45_500)]), CAPS) == pytest.approx(14.5)
    assert remaining_s(add_calls(empty_usage(), [call(ms=90_000)]), CAPS) == 0


def test_web_search_is_offered_with_the_calls_left_as_max_tool_calls():
    assert web_tools(empty_usage(), CAPS) == ([WEB_SEARCH_TOOL], 5)
    used = add_calls(empty_usage(), [call(web_search_requests=2, web_calls=4)])
    assert web_calls_left(used, CAPS) == 1
    assert web_tools(used, CAPS) == ([WEB_SEARCH_TOOL], 1)


def test_web_search_is_not_offered_once_the_calls_are_used_up():
    used = add_calls(empty_usage(), [call(web_search_requests=3, web_calls=6)])  # one response may overshoot
    assert web_calls_left(used, CAPS) == 0
    assert web_tools(used, CAPS) == ([], None)


def test_web_tools_return_a_copy():
    tools, _ = web_tools(empty_usage(), CAPS)
    tools[0]["changed"] = True
    assert WEB_SEARCH_TOOL == {"type": "web_search"}


# --- the daily budget ----------------------------------------------------------------------------


def budget(store: MemoryStore, limit: float = 1.0) -> DailyBudget:
    return DailyBudget(limit, store.add_daily_usage, today=lambda: DAY)


def test_open_scan_counts_the_scan_and_allows_under_the_limit():
    store = MemoryStore()
    check = asyncio.run(budget(store).open_scan())
    assert check == BudgetCheck("ok") and check.allowed and check.summary == ""
    assert store.daily[DAY]["scans"] == 1


def test_open_scan_refuses_once_the_limit_is_reached():
    store = MemoryStore()
    store.daily[DAY] = {"scans": 5, "input_tokens": 0, "output_tokens": 0, "cost_usd": 1.0}
    check = asyncio.run(budget(store).open_scan())
    assert not check.allowed
    assert check.summary == BUDGET_SUMMARIES["spent"]
    assert store.daily[DAY]["scans"] == 6  # still counted


def test_zero_budget_turns_ai_off():
    assert not asyncio.run(budget(MemoryStore(), limit=0).open_scan()).allowed


def test_open_scan_fails_closed_when_the_database_is_down():
    store = MemoryStore()
    store.daily_error = OSError("no route")
    check = asyncio.run(budget(store).open_scan())
    assert check.state == "unavailable" and not check.allowed


def test_recorded_calls_are_written_together_in_the_background():
    store = MemoryStore()

    async def main():
        daily = budget(store)
        daily.start()
        daily.record(call(prompt=1000, output=100, cost=0.25))
        daily.record(call(prompt=500, output=50, cost=0.5))
        assert await daily.flush()
        await daily.close()

    asyncio.run(main())
    assert store.daily[DAY] == {"scans": 0, "input_tokens": 1500, "output_tokens": 150, "cost_usd": 0.75}


def test_unsaved_costs_count_against_the_budget():
    store = MemoryStore()

    async def main():
        daily = budget(store)  # writer not started: nothing is saved yet
        daily.record(call(cost=0.6))
        first = await daily.open_scan()
        daily.record(call(cost=0.6))
        return first, await daily.open_scan()

    first, second = asyncio.run(main())
    assert first.allowed and not second.allowed
    assert store.daily[DAY]["cost_usd"] == 0  # only the scan counts reached the database


def test_failed_writes_are_logged_and_still_counted_in_memory(caplog):
    store = MemoryStore()

    async def main():
        daily = budget(store)
        daily.start()
        store.daily_error = OSError("down")
        daily.record(call(cost=2.0))
        assert await daily.flush()
        store.daily_error = None
        check = await daily.open_scan()
        await daily.close()
        return check

    assert not asyncio.run(main()).allowed
    assert "Could not save daily usage" in caplog.text


def test_allows_checks_the_spend_without_counting_a_scan():
    store = MemoryStore()
    assert asyncio.run(budget(store).allows())
    assert store.daily[DAY]["scans"] == 0
    store.daily[DAY]["cost_usd"] = 1.0
    assert not asyncio.run(budget(store).allows())


def test_allows_is_false_when_the_database_is_down():
    store = MemoryStore()
    store.daily_error = OSError("no route")
    assert not asyncio.run(budget(store).allows())
