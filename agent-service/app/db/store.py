"""The scan API's database operations, behind one small interface.

PgScanStore runs them on the shared pool; tests use an in-memory fake.
Each method is one or two round trips to the database in Singapore.
"""

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Protocol

from app.budget.daily import DailyDelta
from app.budget.scan import ScanUsage
from app.db import queries as q
from app.db.pool import Pool
from app.graph.context import PublishedScan
from app.llm.claude import CallUsage
from app.rag.confirmations import PastConfirmation, past_confirmation


class ScanStore(Protocol):
    async def create(self, url: str, canonical_url: str, domain: str) -> str: ...
    async def mark_awaiting(
        self, scan_id: str, request: Mapping[str, Any], usage: ScanUsage | None = None
    ) -> None: ...
    async def mark_failed(self, scan_id: str, usage: ScanUsage | None = None) -> None: ...
    async def claim_for_confirmation(self, scan_id: str) -> int | None: ...
    async def get(self, scan_id: str) -> dict[str, Any] | None: ...
    async def trace_events(self, scan_id: str) -> list[dict[str, Any]]: ...
    async def save_trace_events(self, events: Sequence[q.TraceEvent]) -> None: ...
    async def save_published(self, result: PublishedScan) -> None: ...
    async def fail_stale_scans(self, idle_s: float, summary: str) -> list[str]: ...
    async def add_daily_usage(self, day: date, delta: DailyDelta) -> float: ...
    async def confirmation_by_url(self, canonical_url: str) -> PastConfirmation | None: ...
    async def confirmation_by_identifier(self, identifiers: Sequence[str]) -> PastConfirmation | None: ...
    # The auto 3D model (app/model3d/jobs.py)
    async def update_model(self, scan_id: str, fields: q.ScanUpdate) -> None: ...
    async def ready_model_for(
        self, scan_id: str, canonical_url: str, identifiers: Sequence[str]
    ) -> dict[str, Any] | None: ...
    async def add_scan_usage(self, scan_id: str, usage: CallUsage) -> None: ...
    async def last_trace_seq(self, scan_id: str) -> int: ...
    async def fail_stale_models(self, reason: str, summary: str) -> list[str]: ...


def usage_fields(usage: ScanUsage | None) -> q.ScanUpdate:
    """The scan's Claude totals as scans columns (nothing if it made no calls)."""
    if not usage:
        return {}
    return {
        "input_tokens": usage["input_tokens"],
        "output_tokens": usage["output_tokens"],
        "cost_usd_estimate": usage["cost_usd"],
    }


class PgScanStore:
    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    async def create(self, url: str, canonical_url: str, domain: str) -> str:
        async with self._pool.connection() as conn:
            return await q.create_scan(conn, url, canonical_url, domain)

    async def mark_awaiting(
        self, scan_id: str, request: Mapping[str, Any], usage: ScanUsage | None = None
    ) -> None:
        """Save what the graph found (and what its Claude calls used) when it pauses for confirmation."""
        fields: q.ScanUpdate = {
            "status": "awaiting_confirmation", "identity": request.get("identity") or {}, **usage_fields(usage)
        }
        if request.get("dims"):
            fields["dims"] = request["dims"]
        if request.get("confidence") is not None:
            fields["confidence"] = request["confidence"]
        async with self._pool.connection() as conn:
            await q.update_scan(conn, scan_id, fields)

    async def mark_failed(self, scan_id: str, usage: ScanUsage | None = None) -> None:
        async with self._pool.connection() as conn:
            await q.update_scan(conn, scan_id, {"status": "failed", **usage_fields(usage)})

    async def claim_for_confirmation(self, scan_id: str) -> int | None:
        async with self._pool.connection() as conn:
            return await q.claim_for_confirmation(conn, scan_id)

    async def get(self, scan_id: str) -> dict[str, Any] | None:
        async with self._pool.connection() as conn:
            row = await q.get_scan(conn, scan_id)
        return dict(row) if row else None

    async def trace_events(self, scan_id: str) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn:
            return [dict(row) for row in await q.list_trace_events(conn, scan_id)]

    async def save_trace_events(self, events: Sequence[q.TraceEvent]) -> None:
        async with self._pool.connection() as conn:
            await q.insert_trace_events(conn, events)

    async def save_published(self, result: PublishedScan) -> None:
        """Store the confirmation, then mark the scan done (a failed insert leaves it not done)."""
        async with self._pool.connection() as conn:
            await q.insert_confirmation(conn, {
                "scan_id": result["scan_id"],
                "canonical_url": result["canonical_url"],
                "identifier": result["identifier"],
                "title": result["title"],
                "category_id": result.get("category_id"),
                "dims": dict(result["confirmed"]),
                "source_method": result["source_method"],
                "source_url": result["source_url"],
            })
            await q.update_scan(conn, result["scan_id"], {
                "status": "done",
                "confirmed": dict(result["confirmed"]),
                "fitbox_url": result["fitbox_url"],
            })

    async def confirmation_by_url(self, canonical_url: str) -> PastConfirmation | None:
        async with self._pool.connection() as conn:
            return past_confirmation(await q.latest_confirmation_for_url(conn, canonical_url))

    async def confirmation_by_identifier(self, identifiers: Sequence[str]) -> PastConfirmation | None:
        if not identifiers:
            return None
        async with self._pool.connection() as conn:
            return past_confirmation(await q.latest_confirmation_for_identifiers(conn, identifiers))

    async def category_norms(self) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn:
            return [dict(row) for row in await q.list_category_norms(conn)]

    async def fail_stale_scans(self, idle_s: float, summary: str) -> list[str]:
        async with self._pool.connection() as conn:
            return await q.fail_stale_scans(conn, idle_s, summary)

    async def add_daily_usage(self, day: date, delta: DailyDelta) -> float:
        async with self._pool.connection() as conn:
            return await q.add_daily_usage(
                conn, day, delta["scans"], delta["input_tokens"], delta["output_tokens"], delta["cost_usd"]
            )

    # --- the auto 3D model (app/model3d/jobs.py) ------------------------------------------------

    async def update_model(self, scan_id: str, fields: q.ScanUpdate) -> None:
        async with self._pool.connection() as conn:
            await q.update_scan(conn, scan_id, fields)

    async def ready_model_for(
        self, scan_id: str, canonical_url: str, identifiers: Sequence[str]
    ) -> dict[str, Any] | None:
        async with self._pool.connection() as conn:
            row = await q.ready_model_for(conn, scan_id, canonical_url, identifiers)
        return dict(row) if row else None

    async def add_scan_usage(self, scan_id: str, usage: CallUsage) -> None:
        async with self._pool.connection() as conn:
            await q.add_scan_usage(conn, scan_id, usage.input_tokens, usage.output_tokens, usage.cost_usd)

    async def last_trace_seq(self, scan_id: str) -> int:
        async with self._pool.connection() as conn:
            return await q.last_trace_seq(conn, scan_id)

    async def fail_stale_models(self, reason: str, summary: str) -> list[str]:
        async with self._pool.connection() as conn:
            return await q.fail_stale_models(conn, reason, summary)
