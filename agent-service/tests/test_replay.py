"""Replay mode (app/demo/replay.py): reading recordings and streaming them with their timing."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.demo.replay import (
    RecordingError,
    ReplayLibrary,
    find_by_scan_id,
    find_by_url,
    parse_recording,
    replay_line,
    stream_part,
)

URL = "https://store.example/products/sofa?utm_source=x"
FITBOX = "https://abc.supabase.co/storage/v1/object/public/fitboxes/abc123.glb"


def recording_json(slug: str = "sofa", url: str = URL, start_ms: tuple[int, ...] = (0, 0, 0)) -> dict[str, Any]:
    """A small recording: scan, trace, awaiting_confirmation; then trace, done; then the result."""
    start_lines = [
        {"type": "scan", "scan_id": "abc123", "status": "running"},
        {"type": "trace", "scan_id": "abc123", "seq": 0, "ts": "2026-11-25T10:00:00.000Z",
         "node": "fetch_page", "kind": "tool", "summary": "Fetched the page"},
        {"type": "awaiting_confirmation", "scan_id": "abc123", "dims": {"shape": "box"}, "name": "Sofa"},
    ]
    return {
        "slug": slug,
        "url": url,
        "recorded_at": "2026-11-25T10:00:00Z",
        "start": [{"at_ms": ms, "line": line} for ms, line in zip(start_ms, start_lines, strict=True)],
        "confirm": [
            {"at_ms": 0, "line": {"type": "scan", "scan_id": "abc123", "status": "running"}},
            {"at_ms": 0, "line": {"type": "done", "scan_id": "abc123", "fitbox_url": FITBOX,
                                  "result_path": "/r/abc123"}},
        ],
        "result": {"scan_id": "abc123", "status": "done", "fitbox_url": FITBOX, "model_url": None},
    }


def write(directory: Path, data: dict[str, Any], name: str | None = None) -> Path:
    path = directory / f"{name or data['slug']}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# --- parsing ------------------------------------------------------------------------------------


def test_a_recording_parses_into_timed_lines():
    recording = parse_recording(recording_json(start_ms=(0, 150, 900)))
    assert recording.scan_id == "demo-sofa"
    assert [t.at_ms for t in recording.start] == [0, 150, 900]
    assert recording.confirm[-1].line["type"] == "done"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"slug": "Bad Slug"}, "slug"),
        ({"slug": "x" * 28}, "slug"),
        ({"url": ""}, "url"),
        ({"result": None}, "result"),
        ({"start": []}, "start"),
        ({"confirm": [{"at_ms": -1, "line": {}}]}, "confirm"),
        ({"confirm": [{"at_ms": 1.5, "line": {}}]}, "confirm"),
        ({"start": [{"at_ms": 0}]}, "start"),
    ],
)
def test_a_broken_recording_names_the_problem(change, message):
    with pytest.raises(RecordingError, match=message):
        parse_recording({**recording_json(), **change})


def test_a_recording_must_be_an_object():
    with pytest.raises(RecordingError):
        parse_recording([1, 2])


# --- finding ------------------------------------------------------------------------------------


def test_find_by_url_compares_canonical_forms(tmp_path):
    write(tmp_path, recording_json())
    # canonical_url drops tracking parameters, so the clean link matches too.
    assert find_by_url(tmp_path, "https://store.example/products/sofa") is not None
    assert find_by_url(tmp_path, "https://store.example/products/table") is None


def test_find_by_url_skips_files_that_dont_parse(tmp_path, caplog):
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    write(tmp_path, recording_json())
    assert find_by_url(tmp_path, "https://store.example/products/sofa") is not None
    assert find_by_url(tmp_path, "https://store.example/products/table") is None  # reads every file
    assert "broken.json" in caplog.text


def test_find_by_url_in_a_missing_directory_finds_nothing(tmp_path):
    assert find_by_url(tmp_path / "nope", "https://store.example/products/sofa") is None


def test_find_by_scan_id_reads_only_replay_ids(tmp_path):
    write(tmp_path, recording_json())
    assert find_by_scan_id(tmp_path, "demo-sofa") is not None
    assert find_by_scan_id(tmp_path, "sofa") is None  # a real scan id
    assert find_by_scan_id(tmp_path, "demo-table") is None  # no such recording
    assert find_by_scan_id(tmp_path, "demo-..") is None  # never a path outside the directory


def test_find_by_scan_id_needs_the_file_name_to_match_the_slug(tmp_path):
    write(tmp_path, recording_json(slug="table"), name="sofa")
    assert find_by_scan_id(tmp_path, "demo-sofa") is None


def test_the_view_carries_the_replay_id_and_slug():
    view = parse_recording(recording_json()).view()
    assert (view["scan_id"], view["demo_slug"], view["fitbox_url"]) == ("demo-sofa", "sofa", FITBOX)


def test_replay_is_on_with_the_header_or_always_in_replay_only_mode(tmp_path):
    library = ReplayLibrary(tmp_path)
    assert library.is_on("1") and library.is_on(" true ")
    assert not library.is_on("") and not library.is_on("0")
    assert ReplayLibrary(tmp_path, only=True).is_on("")


# --- streaming ----------------------------------------------------------------------------------


def test_replay_line_swaps_the_id_the_trace_time_and_the_result_path():
    now = datetime(2026, 11, 28, 9, 30, tzinfo=UTC)
    trace = replay_line({"type": "trace", "scan_id": "abc", "ts": "2026-11-25T10:00:00.000Z"}, "demo-sofa", now)
    done = replay_line({"type": "done", "scan_id": "abc", "result_path": "/r/abc"}, "demo-sofa", now)
    assert trace == {"type": "trace", "scan_id": "demo-sofa", "ts": "2026-11-28T09:30:00.000Z"}
    assert done["result_path"] == "/r/demo-sofa"


def test_stream_part_waits_until_each_recorded_offset():
    recording = parse_recording(recording_json(start_ms=(0, 150, 900)))
    now = [0.0]
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(round(seconds, 3))
        now[0] += seconds

    async def collect() -> list[dict[str, Any]]:
        return [json.loads(chunk) async for chunk in stream_part(recording, "start", sleep, lambda: now[0])]

    lines = asyncio.run(collect())
    assert waits == [0.15, 0.75]  # the first line goes at once; the others keep their gaps
    assert [line["type"] for line in lines] == ["scan", "trace", "awaiting_confirmation"]
    assert {line["scan_id"] for line in lines} == {"demo-sofa"}


def test_stream_part_does_not_wait_when_it_is_already_late():
    recording = parse_recording(recording_json(start_ms=(0, 100, 200)))
    now = [0.0]
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    def slow_clock() -> float:
        now[0] += 0.5  # every look at the clock is half a second later
        return now[0]

    async def collect() -> int:
        return len([chunk async for chunk in stream_part(recording, "start", sleep, slow_clock)])

    assert asyncio.run(collect()) == 3
    assert waits == []
