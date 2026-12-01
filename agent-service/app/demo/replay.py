"""Replay mode (plan section 10): recorded demo scans streamed with their original timing.

scripts/record_demo.py runs each demo URL through the real backend and saves
demo/recordings/<slug>.json:

    {"slug", "url", "recorded_at",
     "start":   [{"at_ms", "line"}, ...]   POST /scans, from "scan" to "awaiting_confirmation"
     "confirm": [{"at_ms", "line"}, ...]   POST /scans/{id}/confirm, up to "done"
     "result":  {...}}                      GET /scans/{id} once the scan (and its 3D model) finished

`at_ms` counts from the moment the request was sent. A replayed scan's id is
"demo-<slug>": its confirm and GET are answered from the same file, so replay
reads only these JSON files and needs neither Supabase nor OpenAI.

Replay is on for a request when the browser sends `x-demo-replay: 1` (the
hidden ?replay=1 on the paste page), or for every request when the backend
runs with DEMO_REPLAY_ONLY=true (the offline fallback, which has no database).
A URL without a recording then runs the real graph, or gets a 503 offline.
"""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.observability.trace import iso_ts
from app.tools.urls import canonical_url

log = logging.getLogger(__name__)

RECORDINGS_DIR = Path(__file__).resolve().parents[3] / "demo" / "recordings"
REPLAY_PREFIX = "demo-"
# A scan id is at most 32 characters (app/api/scans.py), "demo-" included.
SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,26}$")
REPLAY_ON = {"1", "true", "on", "yes"}

Part = Literal["start", "confirm"]
Sleep = Callable[[float], Awaitable[None]]


class RecordingError(ValueError):
    """A recording file is missing a field or has the wrong shape."""


@dataclass(frozen=True)
class TimedLine:
    at_ms: int
    line: dict[str, Any]


@dataclass(frozen=True)
class Recording:
    slug: str
    url: str
    start: tuple[TimedLine, ...]
    confirm: tuple[TimedLine, ...]
    result: dict[str, Any]

    @property
    def scan_id(self) -> str:
        return REPLAY_PREFIX + self.slug

    def view(self) -> dict[str, Any]:
        """GET /scans/{id} for the replayed scan: the recorded result under its replay id."""
        return {**self.result, "scan_id": self.scan_id, "demo_slug": self.slug}


def valid_slug(slug: str) -> bool:
    return bool(SLUG_PATTERN.match(slug))


def _timed_lines(raw: Any, part: str) -> tuple[TimedLine, ...]:
    if not isinstance(raw, list) or not raw:
        raise RecordingError(f"'{part}' must be a non-empty list")
    out: list[TimedLine] = []
    for item in raw:
        if not isinstance(item, Mapping) or not isinstance(item.get("line"), Mapping):
            raise RecordingError(f"every '{part}' item needs a 'line' object")
        at_ms = item.get("at_ms")
        if not isinstance(at_ms, int) or isinstance(at_ms, bool) or at_ms < 0:
            raise RecordingError(f"every '{part}' item needs a whole, non-negative 'at_ms'")
        out.append(TimedLine(at_ms, dict(item["line"])))
    return tuple(out)


def parse_recording(data: Any) -> Recording:
    """A Recording from a file's JSON; RecordingError names the first problem."""
    if not isinstance(data, Mapping):
        raise RecordingError("a recording must be a JSON object")
    slug, url, result = data.get("slug"), data.get("url"), data.get("result")
    if not isinstance(slug, str) or not valid_slug(slug):
        raise RecordingError("'slug' must be lower-case letters, digits and dashes, at most 27 characters")
    if not isinstance(url, str) or not url:
        raise RecordingError("'url' is missing")
    if not isinstance(result, Mapping):
        raise RecordingError("'result' must be an object")
    return Recording(
        slug=slug,
        url=url,
        start=_timed_lines(data.get("start"), "start"),
        confirm=_timed_lines(data.get("confirm"), "confirm"),
        result=dict(result),
    )


def read_recording(path: Path) -> Recording | None:
    """The recording in `path`; None (and a warning) if it can't be read or parsed."""
    try:
        return parse_recording(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:  # json.JSONDecodeError and RecordingError are ValueErrors
        log.warning("Skipping demo recording %s: %s", path.name, exc)
        return None


def find_by_url(directory: Path, canonical: str) -> Recording | None:
    """The recording whose URL has this canonical form (the newest file wins)."""
    paths = sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in paths:
        recording = read_recording(path)
        if recording is not None and canonical_url(recording.url) == canonical:
            return recording
    return None


def find_by_scan_id(directory: Path, scan_id: str) -> Recording | None:
    """The recording a replay id ("demo-<slug>") names; None for any other id."""
    if not scan_id.startswith(REPLAY_PREFIX):
        return None
    slug = scan_id.removeprefix(REPLAY_PREFIX)
    if not valid_slug(slug):
        return None
    path = directory / f"{slug}.json"
    if not path.is_file():
        return None
    recording = read_recording(path)
    return recording if recording is not None and recording.slug == slug else None


def replay_line(line: Mapping[str, Any], scan_id: str, now: datetime) -> dict[str, Any]:
    """A recorded line as it is sent again: the replay id, a fresh trace time, a matching result path."""
    out = dict(line)
    if "scan_id" in out:
        out["scan_id"] = scan_id
    if out.get("type") == "trace":
        out["ts"] = iso_ts(now)
    if out.get("type") == "done":
        out["result_path"] = f"/r/{scan_id}"
    return out


def encode(line: Mapping[str, Any]) -> bytes:
    return (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8")


async def stream_part(
    recording: Recording,
    part: Part,
    sleep: Sleep = asyncio.sleep,
    clock: Callable[[], float] | None = None,
) -> AsyncIterator[bytes]:
    """The recorded lines of one request as NDJSON, each sent at its recorded offset."""
    loop_clock = clock or asyncio.get_running_loop().time
    started = loop_clock()
    for timed in getattr(recording, part):
        wait_s = timed.at_ms / 1000 - (loop_clock() - started)
        if wait_s > 0:
            await sleep(wait_s)
        yield encode(replay_line(timed.line, recording.scan_id, datetime.now(UTC)))


@dataclass(frozen=True)
class ReplayLibrary:
    """The recordings in `directory`; `only` is DEMO_REPLAY_ONLY (replay every request)."""

    directory: Path = RECORDINGS_DIR
    only: bool = False

    def is_on(self, header: str) -> bool:
        return self.only or header.strip().lower() in REPLAY_ON

    async def by_url(self, canonical: str) -> Recording | None:
        return await asyncio.to_thread(find_by_url, self.directory, canonical)

    async def by_scan_id(self, scan_id: str) -> Recording | None:
        return await asyncio.to_thread(find_by_scan_id, self.directory, scan_id)
