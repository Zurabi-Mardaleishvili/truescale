"""Claude clients, usage tracking and cost estimates (plan sections 3.6 and 3.8).

Two models only: Haiku for extraction, classification and simple judgments;
Sonnet for the research agent and same-product judgments. Calls go through
the official Anthropic SDK (its built-in retries are left as they are).

Every response's usage (tokens, prompt-cache tokens, web search and fetch
counts) becomes a CallUsage with an estimated cost from the price table in
app/config.py. `on_usage` hooks see every call, so the daily budget
(app/budget/daily.py) counts all of them.

Not sent, on purpose: `temperature` (Haiku 5.5 and Sonnet 5.5 reject any
non-default value, so plan 3.6's temperature=0 would be a 400) and the
server-side refusal `fallbacks` (it can route to a model outside the two
above and outside the price table; a refusal is handled as "no answer").
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, fields, replace
from typing import Any, Literal, Protocol

import langsmith
from anthropic import AsyncAnthropic
from anthropic.types import Message, Usage
from langsmith.wrappers import wrap_anthropic

from app.config import MODEL_PRICES, PRICES_CONFIRMED, WEB_SEARCH_USD_PER_1K, ModelPrice

log = logging.getLogger(__name__)

HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
MODELS = (HAIKU, SONNET)

Effort = Literal["low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class ModelProfile:
    """One model with its request defaults (plan 3.6: cheap_llm and agent_llm)."""

    model: str
    max_tokens: int
    effort: Effort | None = None  # None: the API default (medium on Haiku 5.5, high on Sonnet 5.5)


CHEAP = ModelProfile(HAIKU, max_tokens=1024)
# Room for adaptive thinking plus tool calls in one research-agent turn; the per-scan
# token cap (app/budget/scan.py) is what bounds a scan's spend, not this. Medium effort
# (Sonnet 5.5 defaults to high): the research agent has a 60 s budget for the whole scan.
AGENT = ModelProfile(SONNET, max_tokens=8000, effort="medium")


# --- usage and cost ----------------------------------------------------------------------------


@dataclass(frozen=True)
class CallUsage:
    """What one response used, and its estimated cost."""

    model: str
    input_tokens: int = 0  # uncached input
    output_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0
    cache_read_tokens: int = 0
    web_search_requests: int = 0
    web_fetch_requests: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0

    @property
    def prompt_tokens(self) -> int:
        """All input tokens: uncached, written to the cache and read from it."""
        return self.input_tokens + self.cache_write_5m_tokens + self.cache_write_1h_tokens + self.cache_read_tokens

    @property
    def cache_write_tokens(self) -> int:
        return self.cache_write_5m_tokens + self.cache_write_1h_tokens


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
        + usage.cache_write_5m_tokens * price.cache_write_5m
        + usage.cache_write_1h_tokens * price.cache_write_1h
        + usage.cache_read_tokens * price.cache_read
    )
    return tokens / 1_000_000 + usage.web_search_requests * search_per_1k / 1000


def _cache_writes(usage: Usage) -> tuple[int, int]:
    """(5-minute, 1-hour) cache-write tokens; all 5-minute when the breakdown is missing."""
    if usage.cache_creation is not None:
        return usage.cache_creation.ephemeral_5m_input_tokens, usage.cache_creation.ephemeral_1h_input_tokens
    return usage.cache_creation_input_tokens or 0, 0


def call_usage(
    model: str,
    usage: Usage,
    duration_ms: int = 0,
    prices: Mapping[str, ModelPrice] = MODEL_PRICES,
) -> CallUsage:
    """A response's `usage` as a CallUsage, cost included."""
    write_5m, write_1h = _cache_writes(usage)
    server = usage.server_tool_use
    counted = CallUsage(
        model=model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_write_5m_tokens=write_5m,
        cache_write_1h_tokens=write_1h,
        cache_read_tokens=usage.cache_read_input_tokens or 0,
        web_search_requests=server.web_search_requests if server else 0,
        web_fetch_requests=server.web_fetch_requests if server else 0,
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
        f" web search {usage.web_search_requests}, web fetch {usage.web_fetch_requests},"
        f" ~${usage.cost_usd:.6f}, {usage.duration_ms} ms"
    )


# --- the client --------------------------------------------------------------------------------


class MessageStream(Protocol):
    """What Claude.stream needs from the SDK's AsyncMessageStream."""

    def __aiter__(self) -> AsyncIterator[Any]: ...
    async def get_final_message(self) -> Message: ...


class MessagesAPI(Protocol):
    async def create(self, **params: Any) -> Message: ...
    def stream(self, **params: Any) -> AbstractAsyncContextManager[MessageStream]: ...


class AnthropicLike(Protocol):
    """What Claude needs from AsyncAnthropic (tests pass a fake)."""

    @property
    def messages(self) -> MessagesAPI: ...


UsageHook = Callable[[CallUsage], None]
BlockHook = Callable[[Any], None]  # gets each finished content block of a streamed response


@dataclass(frozen=True)
class Reply:
    message: Message
    usage: CallUsage


def cached_system(text: str) -> list[dict[str, Any]]:
    """The system prompt as one block with a cache breakpoint.

    Tools render before the system prompt, so the breakpoint caches both.
    Prompts under the model's minimum cacheable length (about 512 tokens on
    these models) are simply not cached: no error, no extra cost.
    """
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


class Claude:
    """Sends Messages API requests and reports every response's usage."""

    def __init__(
        self,
        client: AnthropicLike,
        on_usage: Sequence[UsageHook] = (),
        prices: Mapping[str, ModelPrice] = MODEL_PRICES,
    ) -> None:
        self._client = client
        self._hooks = tuple(on_usage)
        self._prices = prices

    def _params(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        system: str | None,
        tools: list[dict[str, Any]] | None,
        tool_choice: dict[str, Any] | None,
        cache_messages: bool = False,
        output_format: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"model": profile.model, "max_tokens": profile.max_tokens, "messages": messages}
        if system:
            params["system"] = cached_system(system)
        if tools:
            params["tools"] = tools
        if tool_choice:
            params["tool_choice"] = tool_choice
        output_config: dict[str, Any] = {}
        if profile.effort:
            output_config["effort"] = profile.effort
        if output_format:  # structured outputs: the first text block is JSON matching the schema
            output_config["format"] = output_format
        if output_config:
            params["output_config"] = output_config
        if cache_messages:  # automatic breakpoint on the last message: agent loops re-send a growing history
            params["cache_control"] = {"type": "ephemeral"}
        return params

    def _report(self, profile: ModelProfile, message: Message, started: float) -> Reply:
        duration_ms = round((time.perf_counter() - started) * 1000)
        usage = call_usage(profile.model, message.usage, duration_ms, self._prices)
        log.info("Claude call %s (request %s)", usage_line(usage), getattr(message, "_request_id", None))
        for hook in self._hooks:
            hook(usage)
        return Reply(message, usage)

    async def create(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        system: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: dict[str, Any] | None = None,
        output_format: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> Reply:
        """One request. `timeout_s` bounds the whole call, SDK retries included (TimeoutError)."""
        params = self._params(profile, messages, system, tools, tool_choice, output_format=output_format)
        started = time.perf_counter()
        async with asyncio.timeout(timeout_s):
            message = await self._client.messages.create(**params)
        return self._report(profile, message, started)

    async def stream(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        system: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        on_block: BlockHook | None = None,
        cache_messages: bool = False,
        timeout_s: float | None = None,
    ) -> Reply:
        """One streamed request; `on_block` sees each content block as soon as it is complete.

        For long turns with server tools: the caller can report each search and
        fetch while the request is still running. A timeout (TimeoutError) or an
        API error reports no usage, like `create`.
        """
        params = self._params(profile, messages, system, tools, None, cache_messages)
        started = time.perf_counter()
        async with asyncio.timeout(timeout_s):
            async with self._client.messages.stream(**params) as stream:
                async for event in stream:
                    if on_block is not None and event.type == "content_block_stop":
                        on_block(event.content_block)
                message = await stream.get_final_message()
        return self._report(profile, message, started)


def make_client(api_key: str, tracer: langsmith.Client | None = None) -> AsyncAnthropic:
    """The app's one AsyncAnthropic client; close it at shutdown (`await client.close()`).

    With a tracer (LANGSMITH_TRACING=true, app/observability/langsmith.py) every
    messages.create is traced through LangSmith's Anthropic wrapper; messages.stream
    (the research agent) is left unwrapped, see below. The API key
    lives on the client, not in the traced request; the tracer scrubs secrets anyway.
    """
    if not PRICES_CONFIRMED:
        log.warning("Claude prices in app/config.py need checking: cost estimates and the daily budget use them")
    client = AsyncAnthropic(api_key=api_key)
    if tracer is None:
        return client
    sdk_stream = client.messages.stream
    wrapped = wrap_anthropic(client, tracing_extra={"client": tracer, "tags": ["truescale"]})
    # langsmith 0.15.1 traces messages.stream with a reducer that calls the SDK's
    # accumulate_event() without the json_bufs argument anthropic 2.9 requires: the
    # TypeError surfaces when the stream ends and fails the research agent. Keep
    # the SDK's own stream (those calls aren't traced to LangSmith; the scan trace
    # still has every step) until a langsmith release is checked to work.
    wrapped.messages.stream = sdk_stream  # type: ignore[method-assign]
    return wrapped
