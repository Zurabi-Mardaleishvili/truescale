"""Per-scan caps on model use (plan section 3.8).

A scan's running totals live in the graph state (ScanState.usage), so they
survive the confirmation interrupt and every node sees what earlier ones
spent. Caps are checked before each model call: a call that starts under
the caps may end a little over them, and the next one doesn't start. When a
cap is hit, the AI step is skipped and the scan goes on to manual entry.

The cost cap counts every call at its estimated price (app/llm/client.py):
uncached input, output, cache writes and cache reads, plus web searches. The
token cap is a second limit on uncached tokens only (uncached input, cache
writes and output): cache reads don't count, since each research-agent turn
re-sends its growing history, which is mostly read from the cache.
"""

from dataclasses import dataclass
from typing import Any, TypedDict

from app.config import DEFAULT_MAX_SCAN_USD
from app.llm.client import CallUsage

WEB_SEARCH_TOOL: dict[str, Any] = {"type": "web_search"}


@dataclass(frozen=True)
class ScanCaps:
    max_tool_calls: int = 6  # the research agent's own tools (render_page, report_candidates, ...)
    web_max_calls: int = 6  # web_search calls of the scan: searches, page opens and in-page finds
    time_limit_s: float = 60.0  # wall time spent in model calls
    max_tokens: int = 60_000  # uncached input + cache writes + output, all calls of the scan
    max_cost_usd: float = DEFAULT_MAX_SCAN_USD  # estimated spend, all calls of the scan (MAX_SCAN_USD)


class ScanUsage(TypedDict):
    llm_calls: int
    input_tokens: int  # all prompt tokens, cached ones included
    cache_read_tokens: int  # the part of input_tokens read from the prompt cache
    output_tokens: int
    cost_usd: float
    llm_ms: int
    tool_calls: int
    web_searches: int  # billed searches
    web_calls: int  # every web_search call: searches, page opens and in-page finds


def empty_usage() -> ScanUsage:
    return {
        "llm_calls": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
        "llm_ms": 0, "tool_calls": 0, "web_searches": 0, "web_calls": 0,
    }


def current_usage(state: dict[str, Any] | Any) -> ScanUsage:
    """The scan's totals so far (zero before the first call)."""
    return {**empty_usage(), **(state.get("usage") or {})}  # type: ignore[typeddict-item]


def add_calls(usage: ScanUsage, calls: list[CallUsage], tool_calls: int = 0) -> ScanUsage:
    """New totals with these calls (and client tool calls) added."""
    total = dict(usage)
    for call in calls:
        total["llm_calls"] += 1
        total["input_tokens"] += call.prompt_tokens
        total["cache_read_tokens"] += call.cache_read_tokens
        total["output_tokens"] += call.output_tokens
        total["cost_usd"] = round(total["cost_usd"] + call.cost_usd, 6)
        total["llm_ms"] += call.duration_ms
        total["web_searches"] += call.web_search_requests
        total["web_calls"] += call.web_calls
    total["tool_calls"] += tool_calls
    return total  # type: ignore[return-value]


def remaining_s(usage: ScanUsage, caps: ScanCaps) -> float:
    return max(0.0, caps.time_limit_s - usage["llm_ms"] / 1000)


COST_STOP = "Stopped: this scan's cost limit was reached"


def capped_tokens(usage: ScanUsage) -> int:
    """What the token cap counts: uncached input, cache writes and output (not cache reads)."""
    return usage["input_tokens"] - usage["cache_read_tokens"] + usage["output_tokens"]


def cap_reached(usage: ScanUsage, caps: ScanCaps) -> str | None:
    """The first cap the scan has used up, in words for the trace; None if the model may be called."""
    if usage["cost_usd"] >= caps.max_cost_usd:
        return "cost"
    if capped_tokens(usage) >= caps.max_tokens:
        return "token"
    if remaining_s(usage, caps) <= 0:
        return "time"
    if usage["tool_calls"] >= caps.max_tool_calls:
        return "tool call"
    return None


def web_calls_left(usage: ScanUsage, caps: ScanCaps) -> int:
    return max(0, caps.web_max_calls - usage["web_calls"])


def web_tools(usage: ScanUsage, caps: ScanCaps) -> tuple[list[dict[str, Any]], int | None]:
    """OpenAI's web search tool and the request's max_tool_calls, for the uses the scan has left.

    max_tool_calls bounds the built-in tool calls of one response, so a single
    request can't go past the scan's web_max_calls. With no calls left the tool
    is not offered at all (and no max_tool_calls is sent).
    """
    left = web_calls_left(usage, caps)
    if left <= 0:
        return [], None
    return [dict(WEB_SEARCH_TOOL)], left
