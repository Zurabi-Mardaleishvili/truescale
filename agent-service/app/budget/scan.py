"""Per-scan caps on Claude use (plan section 3.8).

A scan's running totals live in the graph state (ScanState.usage), so they
survive the confirmation interrupt and every node sees what earlier ones
spent. Caps are checked before each Claude call: a call that starts under
the caps may end a little over them, and the next one doesn't start. When a
cap is hit, the AI step is skipped and the scan goes on to manual entry.

The cost cap counts every call at its estimated price (app/llm/claude.py):
uncached input, output, cache writes and cache reads, plus web searches. The
token cap is a second limit on uncached tokens only (uncached input, cache
writes and output): cache reads don't count, since an agent turn with server
tools re-reads its cached context many times at a tenth of the price.
"""

from dataclasses import dataclass
from typing import Any, TypedDict

from app.config import DEFAULT_MAX_SCAN_USD
from app.llm.claude import CallUsage

WEB_SEARCH_TOOL = "web_search_20260209"
WEB_FETCH_TOOL = "web_fetch_20260209"


@dataclass(frozen=True)
class ScanCaps:
    max_tool_calls: int = 6  # the research agent's own tools (render_page, report_candidates, ...)
    web_search_max_uses: int = 3
    web_fetch_max_uses: int = 3
    time_limit_s: float = 60.0  # wall time spent in Claude calls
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
    web_searches: int
    web_fetches: int


def empty_usage() -> ScanUsage:
    return {
        "llm_calls": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
        "llm_ms": 0, "tool_calls": 0, "web_searches": 0, "web_fetches": 0,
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
        total["web_fetches"] += call.web_fetch_requests
    total["tool_calls"] += tool_calls
    return total  # type: ignore[return-value]


def remaining_s(usage: ScanUsage, caps: ScanCaps) -> float:
    return max(0.0, caps.time_limit_s - usage["llm_ms"] / 1000)


COST_STOP = "Stopped: this scan's cost limit was reached"


def capped_tokens(usage: ScanUsage) -> int:
    """What the token cap counts: uncached input, cache writes and output (not cache reads)."""
    return usage["input_tokens"] - usage["cache_read_tokens"] + usage["output_tokens"]


def cap_reached(usage: ScanUsage, caps: ScanCaps) -> str | None:
    """The first cap the scan has used up, in words for the trace; None if Claude may be called."""
    if usage["cost_usd"] >= caps.max_cost_usd:
        return "cost"
    if capped_tokens(usage) >= caps.max_tokens:
        return "token"
    if remaining_s(usage, caps) <= 0:
        return "time"
    if usage["tool_calls"] >= caps.max_tool_calls:
        return "tool call"
    return None


def web_tools(usage: ScanUsage, caps: ScanCaps) -> list[dict[str, Any]]:
    """Claude's web search and web fetch server tools, limited to the uses the scan has left.

    A tool with no uses left is not offered at all. `strict` makes the server hold
    Sonnet's direct calls to the tool's input schema (unstrict, it sometimes sent
    {"params": {"query": ...}}, which the server rejects as invalid_tool_input).

    Web search is direct-only (`allowed_callers: ["direct"]`, no dynamic filtering):
    web_fetch may open only URLs already in the conversation, and the URLs of a
    search run inside code execution didn't count, so the agent couldn't read the
    manufacturer pages and PDFs it found (url_not_in_prior_context). Web fetch keeps
    its default callers.
    """
    tools = []
    searches = caps.web_search_max_uses - usage["web_searches"]
    fetches = caps.web_fetch_max_uses - usage["web_fetches"]
    if searches > 0:
        tools.append({"type": WEB_SEARCH_TOOL, "name": "web_search", "max_uses": searches, "strict": True,
                      "allowed_callers": ["direct"]})
    if fetches > 0:
        tools.append({"type": WEB_FETCH_TOOL, "name": "web_fetch", "max_uses": fetches, "strict": True})
    return tools
