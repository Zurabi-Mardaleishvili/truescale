"""Running the scan graph and turning it into NDJSON lines (plan section 5).

Each line is one JSON object with a "type":
    scan                   first line: {"scan_id", "status"}
    trace                  a trace event (plan 3.7 schema)
    awaiting_confirmation  last line of POST /scans: dims, confidence, evidence, images, identity, name
    done                   last line of POST /scans/{id}/confirm: fitbox_url, result_path
                           (with ENABLE_AUTO_3D, the scan's 3D model is queued just before it:
                           app/model3d/jobs.py builds it in the background)
    error                  last line when the run failed: message

Before the graph runs, POST /scans looks for a confirmed result for the same
canonical URL (app/rag/confirmations.py); on a match the graph starts at the
confirm step, and the store isn't fetched. A rescan skips that lookup and the
graph's lookup by identifier.

A run happens in a background task that feeds a queue; the response only
reads the queue. If the browser goes away (a reload), the run still finishes
and saves its result, and GET /scans/{id} picks it up.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from app.budget.daily import BudgetCheck, DailyBudget
from app.budget.scan import ScanUsage
from app.db.queries import TraceEvent
from app.db.store import ScanStore
from app.graph.build import RUN_OPTIONS, ScanGraph
from app.graph.context import ScanContext
from app.graph.state import Dims
from app.model3d.jobs import ModelJob, ModelJobs, job_from_state
from app.observability.trace import ScanTrace, TraceSink, event_json, iso_ts, make_trace, trace_from_custom
from app.rag.confirmations import (
    PastConfirmation,
    found_summary,
    lookup_identifiers,
    public_recall,
    url_recall_input,
)
from app.verify.confidence import level

log = logging.getLogger(__name__)

Line = dict[str, Any]

INTERRUPT_KEY = "__interrupt__"
FAILED_MESSAGE = "Something went wrong with this scan. Try again, or enter the dimensions yourself."
WAITING_SUMMARY = "Waiting for you to confirm the dimensions"
BUDGET_NODE = "budget"
RECALL_NODE = "recall"
RESCAN_SUMMARY = "Rescan: measuring again without saved results"
STALE_AFTER_S = 10 * 60
STALE_SUMMARY = "Marked as failed: the backend stopped while this scan was running"


def thread_config(scan_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": scan_id}}


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return iso_ts(value)
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Not JSON serializable: {type(value).__name__}")


def encode_line(line: Line) -> bytes:
    return (json.dumps(line, ensure_ascii=False, default=_json_default) + "\n").encode("utf-8")


def trace_line(event: TraceEvent) -> Line:
    return {"type": "trace", **event_json(event)}


@dataclass
class RunOutcome:
    """What a run ended with: the interrupt payload, if it paused, and the merged node updates."""

    interrupt: dict[str, Any] | None = None
    updates: dict[str, Any] = field(default_factory=dict)


class RunRegistry:
    """Keeps background runs referenced, and cancels them at shutdown."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()

    def stream(self, lines: AsyncIterator[Line]) -> AsyncIterator[bytes]:
        queue: asyncio.Queue[Line | None] = asyncio.Queue()

        async def pump() -> None:
            try:
                async for line in lines:
                    queue.put_nowait(line)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(pump())
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return self._read(queue)

    @staticmethod
    async def _read(queue: "asyncio.Queue[Line | None]") -> AsyncIterator[bytes]:
        while (line := await queue.get()) is not None:
            yield encode_line(line)

    def _finished(self, task: "asyncio.Task[None]") -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.error("Scan run crashed", exc_info=exc)

    async def shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


@dataclass
class ScanService:
    graph: ScanGraph
    context: ScanContext
    store: ScanStore
    sink: TraceSink
    budget: DailyBudget | None = None  # None: no daily cap (tests)
    runs: RunRegistry = field(default_factory=RunRegistry)
    models: ModelJobs | None = None  # None: ENABLE_AUTO_3D is off, the Fit Box is the result

    def start(self, scan_id: str, url: str, canonical_url: str, rescan: bool = False) -> AsyncIterator[bytes]:
        """Run the graph up to the confirmation interrupt, as NDJSON. `rescan` skips confirmed results."""
        return self.runs.stream(self._start_lines(scan_id, url, canonical_url, rescan))

    def confirm(self, scan_id: str, confirmed: Dims, first_seq: int) -> AsyncIterator[bytes]:
        """Resume with the user's dimensions and run to the end, as NDJSON."""
        return self.runs.stream(self._confirm_lines(scan_id, confirmed, first_seq))

    async def view(self, scan_id: str) -> dict[str, Any] | None:
        """The scan row, its evidence from the checkpoint and its trace events."""
        row, events, snapshot = await asyncio.gather(
            self.store.get(scan_id),
            self.store.trace_events(scan_id),
            self.graph.aget_state(thread_config(scan_id)),
        )
        if row is None:
            return None
        return scan_view(row, snapshot.values or {}, events)

    async def _graph_lines(
        self, graph_input: Any, scan_id: str, trace: ScanTrace, outcome: RunOutcome
    ) -> AsyncIterator[Line]:
        async for part in self.graph.astream(
            graph_input, thread_config(scan_id), context=self.context, **RUN_OPTIONS
        ):
            if part["type"] == "custom":
                if (node_trace := trace_from_custom(part["data"])) is not None:
                    yield trace_line(trace.record(node_trace))
            elif part["type"] == "updates":
                for node, update in part["data"].items():
                    if node == INTERRUPT_KEY:
                        outcome.interrupt = update[0].value
                    elif isinstance(update, Mapping):
                        outcome.updates.update(update)

    async def _start_lines(self, scan_id: str, url: str, canonical_url: str, rescan: bool) -> AsyncIterator[Line]:
        yield {"type": "scan", "scan_id": scan_id, "status": "running"}
        trace = ScanTrace(scan_id, first_seq=0, sink=self.sink)
        outcome = RunOutcome()
        check, past = await asyncio.gather(self._check_budget(), self._recall_by_url(canonical_url, rescan))
        if not check.allowed:
            yield trace_line(trace.record(make_trace(BUDGET_NODE, "decision", check.summary)))
        if rescan:
            yield trace_line(trace.record(make_trace(RECALL_NODE, "decision", RESCAN_SUMMARY)))
        if past is not None:
            yield trace_line(trace.record(make_trace(RECALL_NODE, "decision", found_summary(past, "url"))))
        graph_input = {
            "scan_id": scan_id, "url": url, "canonical_url": canonical_url, "research_rounds": 0,
            "llm_allowed": check.allowed, "use_past": not rescan,
        } | (url_recall_input(past, url) if past is not None else {})
        try:
            async for line in self._graph_lines(graph_input, scan_id, trace, outcome):
                yield line
            if outcome.interrupt is None:
                raise RuntimeError("The graph ended without pausing for confirmation.")
            await self.store.mark_awaiting(scan_id, outcome.interrupt, outcome.updates.get("usage"))
            yield trace_line(trace.record(make_trace("human_confirm", "decision", WAITING_SUMMARY)))
            yield {"type": "awaiting_confirmation", "scan_id": scan_id, **outcome.interrupt}
        except Exception:
            yield await self._failed(scan_id, outcome.updates.get("usage"))

    async def _confirm_lines(self, scan_id: str, confirmed: Dims, first_seq: int) -> AsyncIterator[Line]:
        yield {"type": "scan", "scan_id": scan_id, "status": "running"}
        trace = ScanTrace(scan_id, first_seq=first_seq, sink=self.sink)
        outcome = RunOutcome()
        try:
            async for line in self._graph_lines(Command(resume=confirmed), scan_id, trace, outcome):
                yield line
            fitbox_url = outcome.updates.get("fitbox_url")
            if not fitbox_url:
                raise RuntimeError("The graph ended without a Fit Box.")
            if self.models is not None:  # before `done`, so the result page's first GET sees "queued"
                await self.models.enqueue(scan_id, trace.next_seq)
            yield {"type": "done", "scan_id": scan_id, "fitbox_url": fitbox_url, "result_path": f"/r/{scan_id}"}
        except Exception:
            yield await self._failed(scan_id)

    async def model_job(self, scan_id: str) -> ModelJob | None:
        """What the 3D model job needs, from the finished scan's checkpoint."""
        snapshot = await self.graph.aget_state(thread_config(scan_id))
        state = snapshot.values or {}
        identifiers = lookup_identifiers(state.get("identity") or {})
        recalled = (state.get("recalled") or {}).get("identifier")
        if isinstance(recalled, str) and recalled.strip().upper() not in identifiers:
            identifiers.append(recalled.strip().upper())
        return job_from_state(scan_id, state, identifiers)

    async def _recall_by_url(self, canonical_url: str, rescan: bool) -> PastConfirmation | None:
        """The latest confirmed result for this URL; None on a rescan, no match or a failed lookup."""
        if rescan:
            return None
        try:
            return await self.store.confirmation_by_url(canonical_url)
        except Exception:
            log.exception("Confirmation lookup by URL failed; measuring as usual")
            return None

    async def _check_budget(self) -> BudgetCheck:
        """Count the scan against today's AI budget; without a budget every scan may use the models."""
        return BudgetCheck("ok") if self.budget is None else await self.budget.open_scan()

    async def _failed(self, scan_id: str, usage: ScanUsage | None = None) -> Line:
        """Log the error, mark the scan failed (best effort, with its LLM usage) and build the error line."""
        log.exception("Scan %s failed", scan_id)
        try:
            await self.store.mark_failed(scan_id, usage)
        except Exception:
            log.exception("Could not mark scan %s as failed", scan_id)
        return {"type": "error", "scan_id": scan_id, "message": FAILED_MESSAGE}


async def fail_stale_scans(store: ScanStore) -> list[str]:
    """At startup: scans still 'running' belong to a backend that stopped
    (a run lives inside its process), so fail those idle for 10 minutes.
    Logged, never raised: a failure here must not stop the backend starting."""
    try:
        failed = await store.fail_stale_scans(STALE_AFTER_S, STALE_SUMMARY)
    except Exception:
        log.exception("Could not clean up stale scans")
        return []
    if failed:
        log.warning("Marked %d stale scans as failed: %s", len(failed), ", ".join(failed))
    return failed


PUBLIC_TRACE_FIELDS = ("seq", "ts", "node", "kind", "summary", "duration_ms")


def scan_view(row: Mapping[str, Any], state: Mapping[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    """GET /scans/{id}: only what the result page (and a reload of the confirm form) shows.

    Anyone with the scan id can read it (the result page opens on phones from a
    QR code), so it leaves out the pasted URL (it can carry tokens), the product
    identity, token counts and costs.
    """
    page = state.get("page") or {}
    done = row["status"] == "done"
    return {
        "scan_id": row["id"],
        "status": row["status"],
        "name": page.get("name"),
        "domain": row["domain"],
        "dims": row["confirmed"] if done else row["dims"],
        "confirmed": done,
        "missing": [] if done else state.get("missing") or [],
        "confidence": row["confidence"],
        "confidence_level": None if row["confidence"] is None else level(float(row["confidence"])),
        "fitbox_url": row["fitbox_url"],
        "model_url": row["model_url"],
        "model_status": row.get("model_status"),  # null when ENABLE_AUTO_3D was off for this scan
        "model_error": row.get("model_error"),
        "evidence": state.get("candidates") or [],
        "size_options": [] if done else state.get("size_options") or [],
        "recalled": None if done else public_recall(state.get("recalled")),
        "images": page.get("images") or [],
        "trace": [event_json({k: e.get(k) for k in PUBLIC_TRACE_FIELDS}) for e in events],
    }
