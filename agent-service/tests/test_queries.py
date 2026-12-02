"""Query helpers that don't need a database."""

import asyncio

import pytest
from psycopg.types.json import Jsonb

from app.db.queries import (
    _ADD_DAILY_USAGE,
    _FAIL_STALE_MODELS,
    _INSERT_TRACE,
    add_scan_usage,
    fail_stale_models,
    last_trace_seq,
    READY_MODEL_CANDIDATES,
    ready_models_for,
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



# --- the auto 3D model ---------------------------------------------------------------


class RecordingConn:
    def __init__(self, one=None, many=()):
        self.calls: list[tuple[str, tuple]] = []
        self._one, self._many = one, list(many)

    async def execute(self, query, params=()):
        self.calls.append((query, params))
        conn = self

        class Cursor:
            rowcount = 1

            async def fetchone(self):
                return conn._one

            async def fetchall(self):
                return conn._many

        return Cursor()


def test_model_stretch_is_stored_as_jsonb():
    assert isinstance(_adapt_scan_value("model_stretch", {"x": 0.1}), Jsonb)
    assert _adapt_scan_value("model_status", "ready") == "ready"


def test_model_columns_are_updatable():
    conn = RecordingConn()
    fields = {"model_status": "ready", "model_error": None, "model_source_image": "https://a/1.jpg", "model_url": "u"}
    asyncio.run(update_scan(conn, "abc", fields))  # type: ignore[arg-type]
    assert len(conn.calls) == 1


def test_ready_model_lookup_matches_url_or_identifier_and_skips_this_scan():
    many = [{"scan_id": "newer", "model_source_image": None}, {"scan_id": "old", "model_source_image": None}]
    conn = RecordingConn(many=many)
    rows = asyncio.run(ready_models_for(conn, "new", "https://shop.test/p", ["KIVIK-1"]))  # type: ignore[arg-type]
    assert [row["scan_id"] for row in rows] == ["newer", "old"]
    ((query, params),) = conn.calls
    assert "s.model_status = 'ready'" in query and "s.id <> %s" in query
    assert "c.canonical_url = %s or upper(c.identifier) = any(%s)" in query
    assert "order by c.created_at desc limit %s" in query
    assert params == ("new", "https://shop.test/p", ["KIVIK-1"], READY_MODEL_CANDIDATES)


def test_scan_usage_is_added_not_overwritten():
    conn = RecordingConn()
    asyncio.run(add_scan_usage(conn, "abc", 100, 20, 0.002))  # type: ignore[arg-type]
    ((query, params),) = conn.calls
    assert "input_tokens = coalesce(input_tokens, 0) + %s" in query
    assert params == (100, 20, 0.002, "abc")


def test_last_trace_seq_defaults_to_minus_one():
    assert asyncio.run(last_trace_seq(RecordingConn(one={"last_seq": -1}), "abc")) == -1  # type: ignore[arg-type]
    assert asyncio.run(last_trace_seq(RecordingConn(one={"last_seq": 7}), "abc")) == 7  # type: ignore[arg-type]


def test_stale_models_are_failed_with_a_trace_event():
    conn = RecordingConn(many=[{"scan_id": "a"}, {"scan_id": "b"}])
    assert asyncio.run(fail_stale_models(conn, "restarted", "summary")) == ["a", "b"]  # type: ignore[arg-type]
    assert conn.calls == [(_FAIL_STALE_MODELS, ("restarted", "summary"))]
    assert "model_status in ('queued', 'generating')" in _FAIL_STALE_MODELS
    assert "'model3d', 'error'" in _FAIL_STALE_MODELS
