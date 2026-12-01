"""The OpenAI client, usage tracking and cost estimates (plan sections 3.6 and 3.8).

Two models only: GPT-6 Luna for extraction, classification and simple
judgments; GPT-6.1 Sol for the research agent and same-product judgments.
Calls go through the official OpenAI SDK's Responses API (its built-in
retries are left as they are).

Every response's usage (tokens, prompt-cache tokens, web search calls)
becomes a CallUsage with an estimated cost from the price table in
app/config.py. `on_usage` hooks see every call, so the daily budget
(app/budget/daily.py) counts all of them.

Requests are sent with `store: false` (nothing kept on OpenAI's side), so a
multi-turn caller re-sends the whole history: Reply.items() gives a
response's output items (reasoning items included) ready to append to it.
Prompt caching is automatic for repeated prefixes; there are no breakpoints
to set. Not sent, on purpose: `temperature` (reasoning models reject it).
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, fields, replace
from typing import Any, Literal, Protocol

import langsmith
from langsmith.wrappers import wrap_openai
from openai import AsyncOpenAI
from openai.types.responses import Response

from app.config import MODEL_PRICES, PRICES_CONFIRMED, WEB_SEARCH_USD_PER_1K, ModelPrice

log = logging.getLogger(__name__)

LUNA = "gpt-6-luna"
SOL = "gpt-6.1-sol"
MODELS = (LUNA, SOL)

Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh"]
Stop = Literal["end", "tool_use", "max_tokens", "refusal"]


@dataclass(frozen=True)
class ModelProfile:
    """One model with its request defaults (plan 3.6: cheap_llm and agent_llm)."""

    model: str
    max_tokens: int  # max_output_tokens: reasoning tokens count against it too
    effort: Effort | None = None  # None: the API default


CHEAP = ModelProfile(LUNA, max_tokens=2048)
# Room for reasoning plus tool calls in one research-agent turn; the per-scan token cap
# (app/budget/scan.py) is what bounds a scan's spend, not this. Medium effort: the
# research agent has a 60 s budget for the whole scan.
AGENT = ModelProfile(SOL, max_tokens=8000, effort="medium")


# --- usage and cost ----------------------------------------------------------------------------


@dataclass(frozen=True)
class CallUsage:
    """What one response used, and its estimated cost."""

    model: str
    input_tokens: int = 0  # uncached input (not read from or written to the cache)
    output_tokens: int = 0  # reasoning tokens included
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    web_search_requests: int = 0  # billed searches
    web_calls: int = 0  # every web_search call: searches, page opens and in-page finds
    cost_usd: float = 0.0
    duration_ms: int = 0

    @property
    def prompt_tokens(self) -> int:
        """All input tokens: uncached, written to the cache and read from it."""
        return self.input_tokens + self.cache_write_tokens + self.cache_read_tokens


def estimate_cost(
    usage: CallUsage,
    prices: Mapping[str, ModelPrice] = MODEL_PRICES,
    search_per_1k: float = WEB_SEARCH_USD_PER_1K,
) -> float:
    """Estimated US dollars for one call. KeyError for a model without a price."""
    price = prices[usage.model]
    tokens = (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_write_tokens * price.cache_write
        + usage.cache_read_tokens * price.cache_read
    )
    return tokens / 1_000_000 + usage.web_search_requests * search_per_1k / 1000


def _web_calls(response: Response) -> tuple[int, int]:
    """(billed searches, all web_search calls). Only "search" actions are billed per call;
    the response's own tool_usage count is used when the API sends it."""
    calls = [item for item in response.output if item.type == "web_search_call"]
    searches = sum(1 for item in calls if getattr(getattr(item, "action", None), "type", None) == "search")
    tool_usage = getattr(response, "tool_usage", None)
    if tool_usage is not None and tool_usage.web_search is not None:
        searches = tool_usage.web_search.num_requests
    return searches, len(calls)


def call_usage(
    model: str,
    response: Response,
    duration_ms: int = 0,
    prices: Mapping[str, ModelPrice] = MODEL_PRICES,
) -> CallUsage:
    """A response's usage as a CallUsage, cost included.

    The API's input_tokens counts every prompt token; cached_tokens (read) and
    cache_write_tokens are parts of it, so the uncached rest is the difference.
    """
    usage = response.usage
    searches, web_calls = _web_calls(response)
    if usage is None:
        counted = CallUsage(model=model, web_search_requests=searches, web_calls=web_calls, duration_ms=duration_ms)
    else:
        details = usage.input_tokens_details
        read = (details.cached_tokens or 0) if details else 0
        written = (getattr(details, "cache_write_tokens", 0) or 0) if details else 0
        counted = CallUsage(
            model=model,
            input_tokens=max(0, usage.input_tokens - read - written),
            output_tokens=usage.output_tokens,
            cache_write_tokens=written,
            cache_read_tokens=read,
            web_search_requests=searches,
            web_calls=web_calls,
            duration_ms=duration_ms,
        )
    return replace(counted, cost_usd=estimate_cost(counted, prices))


_SUMMED = tuple(f.name for f in fields(CallUsage) if f.name != "model")


@dataclass
class UsageTracker:
    """Collects the usage of a group of calls (one extraction, one agent run)."""

    calls: list[CallUsage] = field(default_factory=list)

    def record(self, usage: CallUsage) -> None:
        self.calls.append(usage)

    def total(self) -> CallUsage:
        """The sum of all calls; `model` lists the models used."""
        models = ",".join(dict.fromkeys(c.model for c in self.calls))
        sums = {name: sum(getattr(c, name) for c in self.calls) for name in _SUMMED}
        return CallUsage(model=models, **sums)


def usage_line(usage: CallUsage) -> str:
    """One readable line for logs and scripts."""
    return (
        f"{usage.model}: input {usage.input_tokens}, cache write {usage.cache_write_tokens},"
        f" cache read {usage.cache_read_tokens}, output {usage.output_tokens},"
        f" web search {usage.web_search_requests} (web calls {usage.web_calls}),"
        f" ~${usage.cost_usd:.6f}, {usage.duration_ms} ms"
    )


# --- requests and replies --------------------------------------------------------------------


def function_tool(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """A strict function tool: the API holds the model's arguments to `parameters`
    (every property listed in `required`, additionalProperties false)."""
    return {"type": "function", "name": name, "description": description, "parameters": parameters, "strict": True}


def json_format(name: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Structured output: the reply's text is JSON matching `schema` (strict)."""
    return {"type": "json_schema", "name": name, "schema": schema, "strict": True}


def user_input(content: str | list[dict[str, Any]]) -> dict[str, Any]:
    return {"role": "user", "content": content}


def function_output(call_id: str, output: str) -> dict[str, Any]:
    """The result of one of our function tools, for the next request's input."""
    return {"type": "function_call_output", "call_id": call_id, "output": output}


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: Any  # the parsed JSON arguments; None if they weren't valid JSON


def _arguments(raw: str) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Reply:
    response: Response
    usage: CallUsage

    @property
    def text(self) -> str:
        """The answer's text (all output_text parts joined)."""
        return self.response.output_text

    @property
    def tool_calls(self) -> list[ToolCall]:
        return [
            ToolCall(item.call_id, item.name, _arguments(item.arguments))
            for item in self.response.output
            if item.type == "function_call"
        ]

    @property
    def refused(self) -> bool:
        details = self.response.incomplete_details
        if details is not None and details.reason == "content_filter":
            return True
        return any(
            part.type == "refusal"
            for item in self.response.output if item.type == "message"
            for part in item.content
        )

    @property
    def stop(self) -> Stop:
        """Why the response ended, in the terms the callers check."""
        if self.refused:
            return "refusal"
        details = self.response.incomplete_details
        if self.response.status == "incomplete" and details is not None and details.reason == "max_output_tokens":
            return "max_tokens"
        return "tool_use" if self.tool_calls else "end"

    def items(self) -> list[dict[str, Any]]:
        """The output items as input items, to append to the history for the next request."""
        return [item.to_dict() for item in self.response.output]


# --- the client --------------------------------------------------------------------------------


class ResponseStream(Protocol):
    """What LLM.stream needs from the SDK's AsyncResponseStream."""

    def __aiter__(self) -> AsyncIterator[Any]: ...
    async def get_final_response(self) -> Response: ...


class ResponsesAPI(Protocol):
    async def create(self, **params: Any) -> Response: ...
    def stream(self, **params: Any) -> AbstractAsyncContextManager[ResponseStream]: ...


class OpenAILike(Protocol):
    """What LLM needs from AsyncOpenAI (tests pass a fake)."""

    @property
    def responses(self) -> ResponsesAPI: ...


UsageHook = Callable[[CallUsage], None]
ItemHook = Callable[[Any], None]  # gets each finished output item of a streamed response


class LLM:
    """Sends Responses API requests and reports every response's usage."""

    def __init__(
        self,
        client: OpenAILike,
        on_usage: Sequence[UsageHook] = (),
        prices: Mapping[str, ModelPrice] = MODEL_PRICES,
    ) -> None:
        self._client = client
        self._hooks = tuple(on_usage)
        self._prices = prices

    @staticmethod
    def _params(
        profile: ModelProfile,
        input_items: list[dict[str, Any]],
        instructions: str | None,
        tools: list[dict[str, Any]] | None,
        tool_choice: Any,
        output_format: dict[str, Any] | None,
        max_tool_calls: int | None,
        include: Sequence[str] | None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": profile.model, "input": input_items, "max_output_tokens": profile.max_tokens, "store": False,
        }
        if instructions:
            params["instructions"] = instructions
        if tools:
            params["tools"] = tools
        if tool_choice:
            params["tool_choice"] = tool_choice
        if profile.effort:
            params["reasoning"] = {"effort": profile.effort}
        if output_format:
            params["text"] = {"format": output_format}
        if max_tool_calls is not None:
            params["max_tool_calls"] = max_tool_calls
        if include:
            params["include"] = list(include)
        return params

    def _report(self, profile: ModelProfile, response: Response, started: float) -> Reply:
        duration_ms = round((time.perf_counter() - started) * 1000)
        usage = call_usage(profile.model, response, duration_ms, self._prices)
        log.info("LLM call %s (request %s)", usage_line(usage), getattr(response, "_request_id", None))
        for hook in self._hooks:
            hook(usage)
        return Reply(response, usage)

    async def create(
        self,
        profile: ModelProfile,
        input_items: list[dict[str, Any]],
        *,
        instructions: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        output_format: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> Reply:
        """One request. `timeout_s` bounds the whole call, SDK retries included (TimeoutError)."""
        params = self._params(profile, input_items, instructions, tools, tool_choice, output_format, None, None)
        started = time.perf_counter()
        async with asyncio.timeout(timeout_s):
            response = await self._client.responses.create(**params)
        return self._report(profile, response, started)

    async def stream(
        self,
        profile: ModelProfile,
        input_items: list[dict[str, Any]],
        *,
        instructions: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        on_item: ItemHook | None = None,
        max_tool_calls: int | None = None,
        include: Sequence[str] | None = None,
        timeout_s: float | None = None,
    ) -> Reply:
        """One streamed request; `on_item` sees each output item as soon as it is complete.

        For long turns with web search: the caller can report each search and page
        read while the request is still running. `max_tool_calls` bounds the
        built-in (web search) calls of this response. A timeout (TimeoutError) or an
        API error reports no usage, like `create`.
        """
        params = self._params(profile, input_items, instructions, tools, None, None, max_tool_calls, include)
        started = time.perf_counter()
        async with asyncio.timeout(timeout_s):
            async with self._client.responses.stream(**params) as stream:
                async for event in stream:
                    if on_item is not None and event.type == "response.output_item.done":
                        on_item(event.item)
                response = await stream.get_final_response()
        return self._report(profile, response, started)


def make_client(api_key: str, tracer: langsmith.Client | None = None) -> AsyncOpenAI:
    """The app's one AsyncOpenAI client; close it at shutdown (`await client.close()`).

    With a tracer (LANGSMITH_TRACING=true, app/observability/langsmith.py) every
    responses.create is traced through LangSmith's OpenAI wrapper; responses.stream
    (the research agent) is left unwrapped: langsmith 0.15.1's stream wrapping
    hasn't been checked with this SDK, and a tracing bug must not fail a scan (the
    scan trace still has every step). The API key lives on the client, not in the
    traced request; the tracer scrubs secrets anyway.
    """
    if not PRICES_CONFIRMED:
        log.warning("Model prices in app/config.py need checking: cost estimates and the daily budget use them")
    client = AsyncOpenAI(api_key=api_key)
    if tracer is None:
        return client
    sdk_stream = client.responses.stream
    wrapped = wrap_openai(client, tracing_extra={"client": tracer, "tags": ["truescale"]})
    wrapped.responses.stream = sdk_stream  # type: ignore[method-assign]
    return wrapped
