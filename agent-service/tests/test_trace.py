"""Trace events: schema helpers, the node decorator, sequencing and the background writer."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from langgraph.errors import GraphInterrupt

from app.observability.trace import (
    MAX_SUMMARY,
    ScanTrace,
    TraceSink,
    emit,
    event_json,
    iso_ts,
    make_trace,
    retry_reporter,
    trace_from_custom,
    traced,
)


def test_make_trace_keeps_only_given_metrics():
    trace = make_trace("verifier", "decision", "ok", duration_ms=12)
    assert trace["node"] == "verifier" and trace["kind"] == "decision" and trace["summary"] == "ok"
    assert trace["duration_ms"] == 12
    assert "input_tokens" not in trace
    assert trace["ts"].tzinfo is not None


def test_make_trace_rejects_unknown_kinds_and_trims_summaries():
    with pytest.raises(ValueError):
        make_trace("x", "chatter", "hi")  # type: ignore[arg-type]
    assert len(make_trace("x", "warning", "a" * 1000)["summary"]) == MAX_SUMMARY


def test_emit_and_trace_from_custom_round_trip():
    sent = []
    emit(sent.append, "fetch_page", "tool_call", "Fetching shop.test")
    (payload,) = sent
    assert trace_from_custom(payload)["summary"] == "Fetching shop.test"  # type: ignore[index]


@pytest.mark.parametrize("payload", [None, "text", {"progress": 5}, {"trace": {"kind": "bogus"}}])
def test_other_custom_payloads_are_not_traces(payload):
    assert trace_from_custom(payload) is None


def test_retry_reporter():
    sent = []
    retry_reporter(sent.append, "publish")(1, RuntimeError("HTTP 503"))
    assert sent[0]["trace"]["kind"] == "retry"
    assert sent[0]["trace"]["summary"] == "Attempt 1 failed (HTTP 503); retrying"


# --- @traced -----------------------------------------------------------------


def _runtime(sent: list) -> SimpleNamespace:
    return SimpleNamespace(stream_writer=sent.append)


def _kinds(sent: list) -> list[str]:
    return [p["trace"]["kind"] for p in sent]


def test_traced_wraps_a_node_with_start_and_end():
    @traced("demo", "Starting demo")
    async def node(state, runtime):
        emit(runtime.stream_writer, "demo", "decision", "middle")
        return {"x": state["x"] + 1}

    sent: list = []
    assert asyncio.run(node({"x": 1}, _runtime(sent))) == {"x": 2}
    assert _kinds(sent) == ["node_start", "decision", "node_end"]
    assert sent[0]["trace"]["summary"] == "Starting demo"
    assert sent[-1]["trace"]["duration_ms"] >= 0


def test_traced_reports_errors_without_details():
    @traced("demo", "Starting demo")
    async def node(state, runtime):
        raise KeyError("secret internal detail")

    sent: list = []
    with pytest.raises(KeyError):
        asyncio.run(node({}, _runtime(sent)))
    assert _kinds(sent) == ["node_start", "error"]
    assert sent[-1]["trace"]["summary"] == "demo failed (KeyError)"


def test_traced_lets_interrupts_through_silently():
    @traced("demo", "Starting demo")
    async def node(state, runtime):
        raise GraphInterrupt(())

    sent: list = []
    with pytest.raises(GraphInterrupt):
        asyncio.run(node({}, _runtime(sent)))
    assert _kinds(sent) == ["node_start"]


# --- ScanTrace and serialization ---------------------------------------------


class ListSink:
    def __init__(self) -> None:
        self.events: list = []

    def submit(self, event) -> None:
        self.events.append(event)


def test_scan_trace_numbers_events_from_first_seq():
    sink = ListSink()
    trace = ScanTrace("abc", first_seq=5, sink=sink)  # type: ignore[arg-type]
    first = trace.record(make_trace("n", "node_start", "a"))
    second = trace.record(make_trace("n", "node_end", "b", duration_ms=3))
    assert (first["seq"], second["seq"]) == (5, 6)
    assert first["scan_id"] == "abc"
    assert second["duration_ms"] == 3 and "duration_ms" not in first
    assert sink.events == [first, second]


def test_iso_ts_and_event_json():
    ts = datetime(2026, 11, 28, 10, 15, 3, 120000, tzinfo=UTC)
    assert iso_ts(ts) == "2026-11-28T10:15:03.120Z"
    row = {"seq": 1, "ts": ts, "cost_usd_estimate": Decimal("0.004000"), "input_tokens": None}
    assert event_json(row) == {"seq": 1, "ts": "2026-11-28T10:15:03.120Z", "cost_usd_estimate": 0.004}


# --- TraceSink ---------------------------------------------------------------


def _event(seq: int) -> dict:
    return {"scan_id": "s", "seq": seq, "ts": datetime.now(UTC), "node": "n", "kind": "node_start", "summary": "x"}


def test_sink_writes_in_the_background_and_batches():
    batches: list[list[int]] = []

    async def main():
        gate = asyncio.Event()

        async def write(events):
            batches.append([e["seq"] for e in events])
            await gate.wait()  # the first write is slow: later events pile up

        sink = TraceSink(write)
        sink.start()
        sink.submit(_event(0))  # type: ignore[arg-type]
        await asyncio.sleep(0)  # the worker takes event 0 and blocks in write
        for seq in (1, 2, 3):
            sink.submit(_event(seq))  # type: ignore[arg-type]
        gate.set()
        assert await sink.flush(timeout_s=1)
        await sink.close()

    asyncio.run(main())
    assert batches == [[0], [1, 2, 3]]


def test_sink_survives_a_failed_write():
    written: list[int] = []

    async def main():
        calls = {"n": 0}

        async def write(events):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ConnectionError("database away")
            written.extend(e["seq"] for e in events)

        sink = TraceSink(write)
        sink.start()
        sink.submit(_event(0))  # type: ignore[arg-type]
        assert await sink.flush(timeout_s=1)
        sink.submit(_event(1))  # type: ignore[arg-type]
        assert await sink.flush(timeout_s=1)
        await sink.close()

    asyncio.run(main())
    assert written == [1]


def test_flush_times_out_when_writes_hang():
    async def main():
        async def write(events):
            await asyncio.sleep(10)

        sink = TraceSink(write)
        sink.start()
        sink.submit(_event(0))  # type: ignore[arg-type]
        assert not await sink.flush(timeout_s=0.05)
        await sink.close(timeout_s=0.05)

    asyncio.run(main())
