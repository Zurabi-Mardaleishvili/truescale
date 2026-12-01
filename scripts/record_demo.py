"""Record the demo URLs for replay mode and the offline fallback (plan section 10).

Usage (PowerShell, from agent-service/, with the backend running WITHOUT
DEMO_REPLAY_ONLY, so the real graph runs):
    uv run --env-file .env python ../scripts/record_demo.py                 every URL in demo/urls.yaml
    uv run --env-file .env python ../scripts/record_demo.py round-pool      only these slugs
    uv run --env-file .env python ../scripts/record_demo.py --no-db         skip the demo_recordings insert

For each entry of demo/urls.yaml it does what the browser does, through the
backend at --api (default http://127.0.0.1:8765):
  1. POST /scans and reads the NDJSON stream up to awaiting_confirmation;
  2. POST /scans/{id}/confirm with the entry's `confirm` size, or else the
     proposed one, and reads the stream up to done;
  3. polls GET /scans/{id} until the 3D model (ENABLE_AUTO_3D) is finished,
     at most --model-wait seconds, and keeps that view as the result.
Every line is saved with its time since the request was sent, in
demo/recordings/<slug>.json (app/demo/replay.py reads it back), and the same
events and result are upserted into the demo_recordings table.
The Fit Box (and 3D model) GLBs are downloaded into frontend/public/demo/
as <slug>.glb (and <slug>.model.glb) for the offline frontend.

Each URL is a real scan: it costs LLM credits and counts against the daily
budget. Entries default to rescan: true, so a saved result isn't reused and
the demo shows the real path. For isurve.ge (blocks after one request), run
the backend with DEV_FIXTURES=true so the page comes from eval/fixtures/.
Needs DEMO_ACCESS_CODE and, for the table, DATABASE_URL (values never printed).
"""

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))

from app.demo.replay import valid_slug  # noqa: E402

URLS_FILE = ROOT / "demo" / "urls.yaml"
RECORDINGS_DIR = ROOT / "demo" / "recordings"
GLB_DIR = ROOT / "frontend" / "public" / "demo"
DEFAULT_API = "http://127.0.0.1:8765"
SHAPE_FIELDS = {"box": ("length_mm", "width_mm", "height_mm"), "cylinder": ("diameter_mm", "height_mm")}
MODEL_PENDING = {"queued", "generating"}
POLL_S = 5.0
POLL_TIMEOUT_S = 30.0  # a GET can be slow while the backend runs the 3D model job
STREAM_TIMEOUT = httpx.Timeout(15.0, read=300.0)  # a research round can take a minute or two

UPSERT_SQL = """
insert into public.demo_recordings (url, events, result)
values (%s, %s, %s)
on conflict (url) do update set events = excluded.events, result = excluded.result, created_at = now()
"""


class RecordError(RuntimeError):
    """A demo URL couldn't be recorded; the message says why."""


@dataclass(frozen=True)
class DemoUrl:
    slug: str
    url: str
    rescan: bool = True
    confirm: dict[str, Any] | None = None  # {"shape", "dims"}; None: confirm the proposed size


@dataclass
class Capture:
    lines: list[dict[str, Any]] = field(default_factory=list)  # [{"at_ms", "line"}]

    @property
    def last(self) -> dict[str, Any]:
        return self.lines[-1]["line"] if self.lines else {}


# --- pure parts (tests/test_record_demo.py) ------------------------------------------------------


def read_entries(data: Any) -> list[DemoUrl]:
    """demo/urls.yaml's list of {slug, url, rescan?, confirm?}; ValueError names a bad entry."""
    if data is None:
        return []
    if not isinstance(data, list):
        raise ValueError("demo/urls.yaml must be a list of entries")
    entries: list[DemoUrl] = []
    for i, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise ValueError(f"entry {i} must be a mapping")
        slug, url = item.get("slug"), item.get("url")
        if not isinstance(slug, str) or not valid_slug(slug):
            raise ValueError(f"entry {i}: slug must be lower-case letters, digits and dashes (at most 27)")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError(f"entry {i} ({slug}): url must start with https://")
        confirm = item.get("confirm")
        if confirm is not None:
            confirm = confirm_body(confirm, f"entry {i} ({slug}) confirm")
        entries.append(DemoUrl(slug, url, bool(item.get("rescan", True)), confirm))
    slugs = [e.slug for e in entries]
    if len(set(slugs)) != len(slugs):
        raise ValueError("every slug in demo/urls.yaml must be different")
    return entries


def confirm_body(source: Any, what: str) -> dict[str, Any]:
    """{"shape", "dims"} for POST /confirm from {"shape", "dims": {...}} or a flat Dims dict."""
    if not isinstance(source, dict):
        raise ValueError(f"{what}: no size to confirm")
    shape = source.get("shape") or "box"
    if shape not in SHAPE_FIELDS:
        raise ValueError(f"{what}: shape must be box or cylinder")
    values = source.get("dims") if isinstance(source.get("dims"), dict) else source
    dims: dict[str, float] = {}
    for name in SHAPE_FIELDS[shape]:
        value = values.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"{what}: {name} is missing; add a confirm size for this entry to demo/urls.yaml")
        dims[name] = float(value)
    return {"shape": shape, "dims": dims}


def failure_text(exc: Exception) -> str:
    """The error in words; httpx timeouts have an empty message, so the type always comes first."""
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def recording(entry: DemoUrl, start: Capture, confirm: Capture, result: dict[str, Any]) -> dict[str, Any]:
    """The file app/demo/replay.py reads."""
    return {
        "slug": entry.slug,
        "url": entry.url,
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "start": start.lines,
        "confirm": confirm.lines,
        "result": result,
    }


# --- talking to the backend ----------------------------------------------------------------------


async def post_stream(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> Capture:
    """POST and keep every NDJSON line with its milliseconds since the request was sent."""
    capture = Capture()
    started = time.monotonic()
    async with client.stream("POST", path, json=body, timeout=STREAM_TIMEOUT) as response:
        if response.status_code != 200:
            await response.aread()
            raise RecordError(f"POST {path} answered {response.status_code}: {response.text[:200]}")
        async for raw in response.aiter_lines():
            if not raw.strip():
                continue
            line = json.loads(raw)
            capture.lines.append({"at_ms": int((time.monotonic() - started) * 1000), "line": line})
            if line.get("type") == "trace":
                print(f"  {line.get('node')}: {line.get('summary')}")
    return capture


async def final_view(client: httpx.AsyncClient, scan_id: str, wait_s: float) -> dict[str, Any]:
    """GET /scans/{id}, polled while the 3D model is still being built (at most wait_s)."""
    deadline = time.monotonic() + wait_s
    while True:
        response = await client.get(f"/scans/{scan_id}", timeout=POLL_TIMEOUT_S)
        response.raise_for_status()
        view = response.json()
        if view.get("model_status") not in MODEL_PENDING:
            return view
        if time.monotonic() > deadline:
            print(f"  3D model still {view['model_status']} after {wait_s:.0f} s; recording without it")
            return view
        await asyncio.sleep(POLL_S)


async def download(client: httpx.AsyncClient, url: str | None, path: Path) -> None:
    if not url:
        path.unlink(missing_ok=True)  # no stale model from an earlier recording
        return
    response = await client.get(url, timeout=60.0)
    response.raise_for_status()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(response.content)
    print(f"  saved {path.relative_to(ROOT)} ({len(response.content):,} bytes)")


async def record(client: httpx.AsyncClient, files: httpx.AsyncClient, entry: DemoUrl, model_wait_s: float) -> dict[str, Any]:
    print(f"{entry.slug}: {entry.url}")
    start = await post_stream(client, "/scans", {"url": entry.url, "rescan": entry.rescan})
    if start.last.get("type") != "awaiting_confirmation":
        raise RecordError(f"the scan ended with {start.last.get('type')!r}, not awaiting_confirmation")
    scan_id = start.last["scan_id"]
    body = entry.confirm or confirm_body(start.last.get("dims"), entry.slug)
    print(f"  confirming {body['shape']} {body['dims']}")
    confirm = await post_stream(client, f"/scans/{scan_id}/confirm", body)
    if confirm.last.get("type") != "done":
        raise RecordError(f"the confirm ended with {confirm.last.get('type')!r}, not done")
    result = await final_view(client, scan_id, model_wait_s)
    await download(files, result.get("fitbox_url"), GLB_DIR / f"{entry.slug}.glb")
    await download(files, result.get("model_url"), GLB_DIR / f"{entry.slug}.model.glb")
    return recording(entry, start, confirm, result)


async def save_to_db(recordings: list[dict[str, Any]]) -> None:
    from psycopg import AsyncConnection
    from psycopg.types.json import Jsonb

    async with await AsyncConnection.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for rec in recordings:
            events = {"start": rec["start"], "confirm": rec["confirm"]}
            await conn.execute(UPSERT_SQL, (rec["url"], Jsonb(events), Jsonb(rec["result"])))
    print(f"Saved {len(recordings)} recording(s) to demo_recordings.")


async def main(args: argparse.Namespace) -> int:
    code = os.environ.get("DEMO_ACCESS_CODE", "").strip()
    if not code:
        raise SystemExit("DEMO_ACCESS_CODE is missing: run with uv run --env-file .env.")
    if not args.no_db and not os.environ.get("DATABASE_URL", "").strip():
        raise SystemExit("DATABASE_URL is missing: run with --env-file .env, or pass --no-db.")
    entries = read_entries(yaml.safe_load(URLS_FILE.read_text(encoding="utf-8")))
    if args.slugs:
        unknown = set(args.slugs) - {e.slug for e in entries}
        if unknown:
            raise SystemExit(f"Not in demo/urls.yaml: {', '.join(sorted(unknown))}")
        entries = [e for e in entries if e.slug in args.slugs]
    if not entries:
        raise SystemExit("demo/urls.yaml has no entries yet.")

    headers = {"x-access-code": code, "ngrok-skip-browser-warning": "true"}
    saved: list[dict[str, Any]] = []
    failed: list[str] = []
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    async with (
        httpx.AsyncClient(base_url=args.api, headers=headers) as client,
        httpx.AsyncClient(follow_redirects=True) as files,  # Supabase Storage: no access code sent there
    ):
        for entry in entries:  # one at a time: never a burst of requests to a store
            try:
                rec = await record(client, files, entry, args.model_wait)
            except (RecordError, ValueError, httpx.HTTPError) as exc:
                print(f"  FAILED: {failure_text(exc)}")
                failed.append(entry.slug)
                continue
            path = RECORDINGS_DIR / f"{entry.slug}.json"
            path.write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="")
            print(f"  wrote {path.relative_to(ROOT)}: {len(rec['start'])} + {len(rec['confirm'])} lines")
            saved.append(rec)
    if saved and not args.no_db:
        await save_to_db(saved)
    if failed:
        print(f"Not recorded: {', '.join(failed)}")
    return 1 if failed else 0


def utf8_output(stream: Any) -> None:
    """Print product names in any script: a redirected Windows console defaults to cp1252."""
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Record demo scans for replay mode.")
    parser.add_argument("slugs", nargs="*", help="only these entries of demo/urls.yaml")
    parser.add_argument("--api", default=DEFAULT_API, help=f"backend base URL (default {DEFAULT_API})")
    parser.add_argument("--model-wait", type=float, default=300.0, help="seconds to wait for the 3D model")
    parser.add_argument("--no-db", action="store_true", help="don't upsert into demo_recordings")
    return parser.parse_args(argv)


if __name__ == "__main__":
    utf8_output(sys.stdout)
    # psycopg's async connection can't run on Windows' default Proactor loop.
    sys.exit(asyncio.run(main(parse_args(sys.argv[1:])), loop_factory=asyncio.SelectorEventLoop))
