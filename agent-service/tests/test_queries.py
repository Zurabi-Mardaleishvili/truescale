"""Query helpers that don't need a database."""

import asyncio

import pytest
from psycopg.types.json import Jsonb

from app.db.queries import (
    _ADD_DAILY_USAGE,
    _INSERT_TRACE,
    add_daily_usage,
    _adapt_scan_value,
    _scan_update_query,
    insert_trace_events,
    list_category_norms,
    new_scan_id,
    update_scan,
)


def test_new_scan_id_is_short_and_url_safe():
    ids = {new_scan_id() for _ in range(100)}
    assert len(ids) == 100
    for scan_id in ids:
        assert len(scan_id) == 8
        assert all(c.isalnum() or c in "-_" for c in scan_id)


def test_scan_update_query_quotes_columns():
    query = _scan_update_query(["status", "dims"]).as_string(None)
    assert query == 'update scans set "status" = %s, "dims" = %s where id = %s'


def test_jsonb_columns_are_wrapped():
    assert isinstance(_adapt_scan_value("dims", {"length_mm": 1}), Jsonb)
    assert _adapt_scan_value("dims", None) is None
    assert _adapt_scan_value("status", "done") == "done"


def test_update_scan_rejects_unknown_columns():
    # Raises before touching the connection.
    with pytest.raises(ValueError, match="id"):
        asyncio.run(update_scan(None, "abc", {"id": "x"}))  # type: ignore[arg-type, typeddict-unknown-key]


def test_update_scan_with_no_fields_does_nothing():
    assert asyncio.run(update_scan(None, "abc", {})) is False  # type: ignore[arg-type]


def test_insert_trace_events_with_no_events_does_nothing():
    asyncio.run(insert_trace_events(None, []))  # type: ignore[arg-type]


def test_trace_insert_skips_duplicates():
    assert "on conflict (scan_id, seq) do nothing" in _INSERT_TRACE


def test_add_daily_usage_upserts_and_returns_the_day_total():
    from datetime import date
    from decimal import Decimal

    class Cursor:
        async def fetchone(self):
            return {"cost_usd_estimate": Decimal("0.123456")}

    class Conn:
        def __init__(self):
            self.calls = []

        async def execute(self, query, params):
            self.calls.append((query, params))
            return Cursor()

    conn = Conn()
    total = asyncio.run(add_daily_usage(conn, date(2026, 11, 28), 1, 10, 2, 0.5))  # type: ignore[arg-type]
    assert total == 0.123456
    assert conn.calls == [(_ADD_DAILY_USAGE, (date(2026, 11, 28), 1, 10, 2, 0.5))]
    assert "on conflict (date) do update" in _ADD_DAILY_USAGE
    assert "returning cost_usd_estimate" in _ADD_DAILY_USAGE


def test_list_category_norms_reads_every_column_by_id():
    class Cursor:
        async def fetchall(self):
            return [{"id": "sofa"}]

    class Conn:
        def __init__(self):
            self.queries = []

        async def execute(self, query):
            self.queries.append(query)
            return Cursor()

    conn = Conn()
    assert asyncio.run(list_category_norms(conn)) == [{"id": "sofa"}]  # type: ignore[arg-type]
    (query,) = conn.queries
    assert "id, name, description, shape, min_mm, max_mm, aspect_rules from category_norms" in query
    assert query.endswith("order by id")
