"""Async queries for the end-to-end slice (plan sections 5 and 6).

Every function takes a connection, so callers decide the transaction:
    async with pool.connection() as conn:
        scan_id = await create_scan(conn, ...)
The pool's connections are autocommit, so each call commits on its own.
"""

import secrets
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Literal, NotRequired, TypedDict

from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

Conn = AsyncConnection[DictRow]

ScanStatus = Literal["running", "awaiting_confirmation", "done", "failed"]
ModelStatus = Literal["queued", "generating", "ready", "failed", "skipped"]  # the auto 3D model
TraceKind = Literal[
    "node_start", "tool_call", "tool_result", "decision", "retry", "warning", "error", "node_end"
]

SCAN_ID_BYTES = 6  # 8 URL-safe characters


class ScanUpdate(TypedDict, total=False):
    status: ScanStatus
    identity: dict[str, Any]
    dims: dict[str, Any]
    confidence: float
    confirmed: dict[str, Any]
    fitbox_url: str
    model_url: str
    model_status: ModelStatus
    model_error: str | None
    model_source_image: str | None
    model_stretch: dict[str, float] | None
    input_tokens: int
    output_tokens: int
    cost_usd_estimate: float


class TraceEvent(TypedDict):
    scan_id: str
    seq: int
    ts: datetime
    node: str
    kind: TraceKind
    summary: str
    duration_ms: NotRequired[int | None]
    input_tokens: NotRequired[int | None]
    output_tokens: NotRequired[int | None]
    cost_usd_estimate: NotRequired[float | None]


class NewConfirmation(TypedDict):
    scan_id: str | None
    canonical_url: str
    identifier: str | None
    title: str | None
    category_id: str | None
    dims: dict[str, Any]
    source_method: str
    source_url: str | None


_SCAN_UPDATABLE = frozenset(ScanUpdate.__annotations__)
_SCAN_JSONB = frozenset({"identity", "dims", "confirmed", "model_stretch"})


def new_scan_id() -> str:
    return secrets.token_urlsafe(SCAN_ID_BYTES)


async def create_scan(conn: Conn, url: str, canonical_url: str, domain: str) -> str:
    """Insert a running scan and return its new public id."""
    scan_id = new_scan_id()
    await conn.execute(
        "insert into scans (id, url, canonical_url, domain) values (%s, %s, %s, %s)",
        (scan_id, url, canonical_url, domain),
    )
    return scan_id


async def get_scan(conn: Conn, scan_id: str) -> DictRow | None:
    cur = await conn.execute("select * from scans where id = %s", (scan_id,))
    return await cur.fetchone()


def _scan_update_query(columns: Sequence[str]) -> sql.Composed:
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = {}").format(sql.Identifier(column), sql.Placeholder()) for column in columns
    )
    return sql.SQL("update scans set {} where id = {}").format(assignments, sql.Placeholder())


def _adapt_scan_value(column: str, value: Any) -> Any:
    return Jsonb(value) if column in _SCAN_JSONB and value is not None else value


async def update_scan(conn: Conn, scan_id: str, fields: ScanUpdate) -> bool:
    """Set the given columns; return False if no scan has this id."""
    unknown = set(fields) - _SCAN_UPDATABLE
    if unknown:
        raise ValueError(f"Not updatable scan columns: {sorted(unknown)}")
    if not fields:
        return False
    columns = list(fields.keys())
    params = [_adapt_scan_value(c, v) for c, v in fields.items()] + [scan_id]
    cur = await conn.execute(_scan_update_query(columns), params)
    return cur.rowcount == 1


_CLAIM_FOR_CONFIRMATION = (
    "update scans set status = 'running'"
    " where id = %s and status = 'awaiting_confirmation'"
    " returning (select coalesce(max(seq), -1) from trace_events where scan_id = %s) as last_seq"
)


async def claim_for_confirmation(conn: Conn, scan_id: str) -> int | None:
    """Move an awaiting scan back to running in one atomic round trip.

    Returns the scan's highest trace seq (-1 if none), so the resumed run
    numbers its events after it; None if the scan is missing or not awaiting
    confirmation (so two confirms can't both resume the graph).
    """
    cur = await conn.execute(_CLAIM_FOR_CONFIRMATION, (scan_id, scan_id))
    row = await cur.fetchone()
    return None if row is None else row["last_seq"]


_FAIL_STALE_SCANS = """
with stale as (
    update scans s set status = 'failed'
    where s.status = 'running'
      and greatest(s.created_at, (select max(t.ts) from trace_events t where t.scan_id = s.id))
          < now() - make_interval(secs => %s)
    returning s.id
)
insert into trace_events (scan_id, seq, node, kind, summary)
select stale.id,
       coalesce((select max(t.seq) from trace_events t where t.scan_id = stale.id), -1) + 1,
       'backend', 'error', %s
from stale
returning scan_id
"""


async def fail_stale_scans(conn: Conn, idle_s: float, summary: str) -> list[str]:
    """Mark 'running' scans with no activity (creation or trace event) for idle_s
    seconds as failed, and give each an error trace event, in one round trip.
    Returns their ids."""
    cur = await conn.execute(_FAIL_STALE_SCANS, (idle_s, summary))
    return [row["scan_id"] for row in await cur.fetchall()]


_FAIL_STALE_MODELS = """
with stale as (
    update scans set model_status = 'failed', model_error = %s
    where model_status in ('queued', 'generating')
    returning id
)
insert into trace_events (scan_id, seq, node, kind, summary)
select stale.id,
       coalesce((select max(t.seq) from trace_events t where t.scan_id = stale.id), -1) + 1,
       'model3d', 'error', %s
from stale
returning scan_id
"""


async def fail_stale_models(conn: Conn, reason: str, summary: str) -> list[str]:
    """At startup: 3D model jobs left queued or generating died with the old process.
    Mark them failed with `reason` and give each an error trace event, in one round trip."""
    cur = await conn.execute(_FAIL_STALE_MODELS, (reason, summary))
    return [row["scan_id"] for row in await cur.fetchall()]


async def last_trace_seq(conn: Conn, scan_id: str) -> int:
    """The scan's highest trace seq, or -1 if it has none."""
    cur = await conn.execute(
        "select coalesce(max(seq), -1) as last_seq from trace_events where scan_id = %s", (scan_id,)
    )
    row = await cur.fetchone()
    return -1 if row is None else row["last_seq"]


async def add_scan_usage(conn: Conn, scan_id: str, input_tokens: int, output_tokens: int, cost_usd: float) -> None:
    """Add a call's usage to the scan's totals (usage after the graph ended, e.g. the photo pick)."""
    await conn.execute(
        "update scans set input_tokens = coalesce(input_tokens, 0) + %s,"
        " output_tokens = coalesce(output_tokens, 0) + %s,"
        " cost_usd_estimate = coalesce(cost_usd_estimate, 0) + %s where id = %s",
        (input_tokens, output_tokens, cost_usd, scan_id),
    )


READY_MODEL_CANDIDATES = 10


async def ready_models_for(
    conn: Conn, scan_id: str, canonical_url: str, identifiers: Sequence[str]
) -> list[DictRow]:
    """Other scans of the same product (canonical URL or identifier) with a ready 3D model, newest first.

    Several, not one: a scan that reused a model keeps no raw file of its own,
    so the job tries each in turn until one has it (app/model3d/jobs.py).
    """
    cur = await conn.execute(
        "select s.id as scan_id, s.model_source_image from confirmations c"
        " join scans s on s.id = c.scan_id"
        " where s.model_status = 'ready' and s.id <> %s"
        " and (c.canonical_url = %s or upper(c.identifier) = any(%s))"
        " order by c.created_at desc limit %s",
        (scan_id, canonical_url, list(identifiers), READY_MODEL_CANDIDATES),
    )
    return await cur.fetchall()


async def find_cached_scan(conn: Conn, canonical_url: str) -> DictRow | None:
    """The newest finished scan of this canonical URL (result cache, plan 3.8)."""
    cur = await conn.execute(
        "select * from scans where canonical_url = %s and status = 'done'"
        " order by created_at desc limit 1",
        (canonical_url,),
    )
    return await cur.fetchone()


_TRACE_COLUMNS = (
    "scan_id", "seq", "ts", "node", "kind", "summary",
    "duration_ms", "input_tokens", "output_tokens", "cost_usd_estimate",
)
_INSERT_TRACE = (
    f"insert into trace_events ({', '.join(_TRACE_COLUMNS)})"
    f" values ({', '.join(['%s'] * len(_TRACE_COLUMNS))})"
    " on conflict (scan_id, seq) do nothing"
)


async def insert_trace_events(conn: Conn, events: Sequence[TraceEvent]) -> None:
    """Insert a batch in one round trip; events already saved are skipped."""
    if not events:
        return
    rows = [tuple(event.get(column) for column in _TRACE_COLUMNS) for event in events]
    async with conn.cursor() as cur:
        await cur.executemany(_INSERT_TRACE, rows)


async def list_trace_events(conn: Conn, scan_id: str, after_seq: int = -1) -> list[DictRow]:
    """Events of a scan with seq > after_seq, in order (for reconnects)."""
    cur = await conn.execute(
        f"select {', '.join(_TRACE_COLUMNS)} from trace_events"
        " where scan_id = %s and seq > %s order by seq",
        (scan_id, after_seq),
    )
    return await cur.fetchall()


_ADD_DAILY_USAGE = """
insert into daily_usage as d (date, scans, input_tokens, output_tokens, cost_usd_estimate)
values (%s, %s, %s, %s, %s)
on conflict (date) do update set
    scans = d.scans + excluded.scans,
    input_tokens = d.input_tokens + excluded.input_tokens,
    output_tokens = d.output_tokens + excluded.output_tokens,
    cost_usd_estimate = d.cost_usd_estimate + excluded.cost_usd_estimate
returning cost_usd_estimate
"""


async def add_daily_usage(
    conn: Conn, day: date, scans: int, input_tokens: int, output_tokens: int, cost_usd: float
) -> float:
    """Add to the day's totals (creating its row) and return the day's estimated cost, in one round trip."""
    cur = await conn.execute(_ADD_DAILY_USAGE, (day, scans, input_tokens, output_tokens, cost_usd))
    row = await cur.fetchone()
    assert row is not None
    return float(row["cost_usd_estimate"])


async def insert_confirmation(conn: Conn, confirmation: NewConfirmation) -> int:
    """Store confirmed dimensions; return the new row id."""
    cur = await conn.execute(
        "insert into confirmations (scan_id, canonical_url, identifier, title, category_id,"
        " dims, source_method, source_url) values (%s, %s, %s, %s, %s, %s, %s, %s)"
        " returning id",
        (
            confirmation["scan_id"],
            confirmation["canonical_url"],
            confirmation["identifier"],
            confirmation["title"],
            confirmation["category_id"],
            Jsonb(confirmation["dims"]),
            confirmation["source_method"],
            confirmation["source_url"],
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return row["id"]


async def list_category_norms(conn: Conn) -> list[DictRow]:
    """Every category_norms row, by id (about 70 rows, read once at startup)."""
    cur = await conn.execute(
        "select id, name, description, shape, min_mm, max_mm, aspect_rules from category_norms order by id"
    )
    return await cur.fetchall()


_CONFIRMATION_COLUMNS = (
    "id, created_at, canonical_url, identifier, title, category_id, dims, source_method, source_url"
)


async def latest_confirmation_for_url(conn: Conn, canonical_url: str) -> DictRow | None:
    """The newest confirmation of this canonical URL, or None."""
    cur = await conn.execute(
        f"select {_CONFIRMATION_COLUMNS} from confirmations where canonical_url = %s"
        " order by created_at desc limit 1",
        (canonical_url,),
    )
    return await cur.fetchone()


async def latest_confirmation_for_identifiers(conn: Conn, identifiers: Sequence[str]) -> DictRow | None:
    """The newest confirmation whose identifier is one of these (upper-cased; compared without case)."""
    if not identifiers:
        return None
    cur = await conn.execute(
        f"select {_CONFIRMATION_COLUMNS} from confirmations where upper(identifier) = any(%s)"
        " order by created_at desc limit 1",
        (list(identifiers),),
    )
    return await cur.fetchone()
