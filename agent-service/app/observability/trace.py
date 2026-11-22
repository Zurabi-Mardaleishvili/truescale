"""Trace events (plan section 3.7): emitted by nodes, streamed, saved in the background.

Nodes emit through LangGraph's custom stream (`runtime.stream_writer`) as
{"trace": {node, kind, summary, ts, ...metrics}}. The API turns each one into
a full TraceEvent (adds scan_id and seq), streams it to the browser at once,
and hands it to the TraceSink, which writes batches to trace_events from a
background task. The stream never waits on the database (Supabase is in Singapore).

Summaries are short and user-facing; raw page text, prompts and tracebacks
stay in the local log.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from functools import wraps
from typing import Any, TypedDict, get_args

from langgraph.errors import GraphBubbleUp

from app.db.queries import TraceEvent, TraceKind
from app.llm.claude import CallUsage

log = logging.getLogger(__name__)

TRACE_KINDS: frozenset[str] = frozenset(get_args(TraceKind))
MAX_SUMMARY = 300
MAX_BATCH = 200

StreamWriter = Callable[[Any], None]


class NodeTrace(TypedDict, total=False):
    """What a node emits; the API adds scan_id and seq."""

    node: str
    kind: TraceKind
    summary: str
    ts: datetime
    duration_ms: int | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd_estimate: float | None


def now() -> datetime:
    return datetime.now(UTC)


def make_trace(
    node: str,
    kind: TraceKind,
    summary: str,
    *,
    duration_ms: int | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cost_usd_estimate: float | None = None,
) -> NodeTrace:
    if kind not in TRACE_KINDS:
        raise ValueError(f"Unknown trace kind: {kind!r}")
    trace: NodeTrace = {"node": node, "kind": kind, "summary": summary[:MAX_SUMMARY], "ts": now()}
    metrics = {
        "duration_ms": duration_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd_estimate": cost_usd_estimate,
    }
    trace.update({k: v for k, v in metrics.items() if v is not None})  # type: ignore[typeddict-item]
    return trace


def call_metrics(usage: CallUsage | None) -> dict[str, Any]:
    """A Claude call's tokens, estimated cost and time as trace-event metrics (none without a call).

    input_tokens counts every prompt token, cached ones included; the cost
    accounts for the cache rates. Each call is reported by exactly one event,
    so a scan's events add up to its total.
    """
    if usage is None:
        return {}
    return {
        "input_tokens": usage.prompt_tokens,
        "output_tokens": usage.output_tokens,
        "cost_usd_estimate": round(usage.cost_usd, 6),
        "duration_ms": usage.duration_ms,
    }


def emit(writer: StreamWriter, node: str, kind: TraceKind, summary: str, **metrics: Any) -> None:
    """Send one trace event on the graph's custom stream."""
    writer({"trace": make_trace(node, kind, summary, **metrics)})


def retry_reporter(writer: StreamWriter, node: str) -> Callable[[int, BaseException], None]:
    """An `on_retry` callback for with_retries that emits a `retry` event."""

    def report(attempt: int, exc: BaseException) -> None:
        emit(writer, node, "retry", f"Attempt {attempt} failed ({exc}); retrying")

    return report


def trace_from_custom(data: Any) -> NodeTrace | None:
    """The trace event inside a custom-stream payload, or None for other payloads."""
    if isinstance(data, Mapping) and isinstance(trace := data.get("trace"), Mapping):
        if trace.get("kind") in TRACE_KINDS:
            return trace  # type: ignore[return-value]
    return None


Node = Callable[..., Awaitable[Any]]


def traced(node: str, start_summary: str) -> Callable[[Node], Node]:
    """Wrap an async node `(state, runtime)` with node_start, node_end and error events.

    Interrupts (GraphBubbleUp) pass through untouched: they are control flow.
    """

    def decorate(fn: Node) -> Node:
        @wraps(fn)  # keeps the signature, so LangGraph still injects `runtime`
        async def wrapper(state: Any, runtime: Any) -> Any:
            writer = runtime.stream_writer
            emit(writer, node, "node_start", start_summary)
            started = time.perf_counter()
            try:
                update = await fn(state, runtime)
            except GraphBubbleUp:
                raise
            except Exception as exc:
                log.exception("Node %s failed", node)
                emit(writer, node, "error", f"{node} failed ({type(exc).__name__})", duration_ms=_ms_since(started))
                raise
            emit(writer, node, "node_end", f"{node} finished", duration_ms=_ms_since(started))
            return update

        return wrapper

    return decorate


def _ms_since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


class ScanTrace:
    """Numbers one run's events for a scan and passes them to the sink."""

    def __init__(self, scan_id: str, first_seq: int, sink: "TraceSink") -> None:
        self.scan_id = scan_id
        self._next_seq = first_seq
        self._sink = sink

    @property
    def next_seq(self) -> int:
        """The seq the next event gets (a follow-on run, like the 3D model, starts here)."""
        return self._next_seq

    def record(self, trace: NodeTrace) -> TraceEvent:
        event: TraceEvent = {
            "scan_id": self.scan_id,
            "seq": self._next_seq,
            "ts": trace.get("ts") or now(),
            "node": trace["node"],
            "kind": trace["kind"],
            "summary": trace["summary"],
        }
        for key in ("duration_ms", "input_tokens", "output_tokens", "cost_usd_estimate"):
            if trace.get(key) is not None:
                event[key] = trace[key]  # type: ignore[literal-required]
        self._next_seq += 1
        self._sink.submit(event)
        return event


def iso_ts(ts: datetime) -> str:
    """2026-11-28T10:15:03.120Z"""
    return ts.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def event_json(event: Mapping[str, Any]) -> dict[str, Any]:
    """A trace event (from a run or a database row) as JSON-ready values."""
    out: dict[str, Any] = {}
    for key, value in event.items():
        if isinstance(value, datetime):
            value = iso_ts(value)
        elif isinstance(value, Decimal):
            value = float(value)
        if value is not None:
            out[key] = value
    return out


WriteEvents = Callable[[Sequence[TraceEvent]], Awaitable[None]]


class TraceSink:
    """Writes trace events to the database from one background task, in batches.

    `submit` never blocks. While one batch is being written, new events queue
    up and go out together in the next one. A failed batch is logged and
    dropped: the events were already streamed, and the scan goes on.
    """

    def __init__(self, write: WriteEvents, max_batch: int = MAX_BATCH) -> None:
        self._write = write
        self._max_batch = max_batch
        self._queue: asyncio.Queue[TraceEvent] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="trace-sink")

    def submit(self, event: TraceEvent) -> None:
        self._queue.put_nowait(event)

    async def flush(self, timeout_s: float = 5.0) -> bool:
        """Wait until everything submitted so far is written (or dropped). False on timeout."""
        try:
            async with asyncio.timeout(timeout_s):
                await self._queue.join()
        except TimeoutError:
            return False
        return True

    async def close(self, timeout_s: float = 5.0) -> None:
        """Write what's queued (up to the timeout), then stop the task."""
        if self._task is None:
            return
        if not await self.flush(timeout_s):
            log.warning("Dropping %d unsaved trace events at shutdown", self._queue.qsize())
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    def _take_batch(self, first: TraceEvent) -> list[TraceEvent]:
        batch = [first]
        while len(batch) < self._max_batch and not self._queue.empty():
            batch.append(self._queue.get_nowait())
        return batch

    async def _run(self) -> None:
        while True:
            batch = self._take_batch(await self._queue.get())
            try:
                await self._write(batch)
            except Exception:
                log.exception("Could not save %d trace events", len(batch))
            finally:
                for _ in batch:
                    self._queue.task_done()
