"""Queries against the real database, inside transactions that always roll back.

Skipped unless DATABASE_URL is set and sql/schema.sql has been applied. Run with:
    uv run --env-file .env pytest tests/test_db_integration.py
"""

import asyncio
import os
from datetime import UTC, datetime

import pytest
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from app.db import queries as q

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")


def run_in_rolled_back_transaction(test):
    """Run `test(conn)` on a SelectorEventLoop (as the server does), then roll back."""

    async def main() -> None:
        conn = await AsyncConnection.connect(
            os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row
        )
        async with conn:
            async with conn.transaction(force_rollback=True):
                await test(conn)

    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)


def _event(scan_id: str, seq: int) -> q.TraceEvent:
    return {
        "scan_id": scan_id, "seq": seq, "ts": datetime.now(UTC),
        "node": "fetch_page", "kind": "node_start", "summary": f"step {seq}",
    }


def test_scan_lifecycle():
    async def test(conn):
        scan_id = await q.create_scan(conn, "https://shop.test/p?a=1", "https://shop.test/p", "shop.test")
        scan = await q.get_scan(conn, scan_id)
        assert scan["status"] == "running"

        assert await q.find_cached_scan(conn, "https://shop.test/p") is None
        dims = {"length_mm": 1200, "width_mm": 600, "height_mm": 750}
        assert await q.update_scan(conn, scan_id, {"status": "done", "dims": dims, "confidence": 0.9})
        cached = await q.find_cached_scan(conn, "https://shop.test/p")
        assert cached["id"] == scan_id
        assert cached["dims"] == dims

        assert await q.update_scan(conn, "no-such-id", {"status": "failed"}) is False

    run_in_rolled_back_transaction(test)


def test_trace_events_are_ordered_and_deduplicated():
    async def test(conn):
        scan_id = await q.create_scan(conn, "https://shop.test/x", "https://shop.test/x", "shop.test")
        await q.insert_trace_events(conn, [_event(scan_id, 1), _event(scan_id, 0)])
        await q.insert_trace_events(conn, [_event(scan_id, 1), _event(scan_id, 2)])
        events = await q.list_trace_events(conn, scan_id)
        assert [e["seq"] for e in events] == [0, 1, 2]
        later = await q.list_trace_events(conn, scan_id, after_seq=1)
        assert [e["seq"] for e in later] == [2]

    run_in_rolled_back_transaction(test)


def test_insert_confirmation():
    async def test(conn):
        scan_id = await q.create_scan(conn, "https://shop.test/y", "https://shop.test/y", "shop.test")
        confirmation_id = await q.insert_confirmation(conn, {
            "scan_id": scan_id, "canonical_url": "https://shop.test/y", "identifier": "ABC-123",
            "title": "Table", "category_id": None, "dims": {"length_mm": 1000},
            "source_method": "jsonld", "source_url": "https://shop.test/y",
        })
        assert isinstance(confirmation_id, int)

    run_in_rolled_back_transaction(test)
