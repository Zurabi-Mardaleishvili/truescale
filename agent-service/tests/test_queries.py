"""Query helpers that don't need a database."""

import asyncio

import pytest
from psycopg.types.json import Jsonb

from app.db.queries import (
    _INSERT_TRACE,
    _adapt_scan_value,
    _scan_update_query,
    insert_trace_events,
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
