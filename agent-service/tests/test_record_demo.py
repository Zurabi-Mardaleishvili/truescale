"""The demo recorder's pure parts (scripts/record_demo.py): reading urls.yaml, the confirm body, the file."""

import importlib.util
import asyncio
import io
from pathlib import Path

import httpx
import pytest
import yaml

from app.demo.replay import parse_recording

SPEC = importlib.util.spec_from_file_location(
    "record_demo", Path(__file__).resolve().parents[2] / "scripts" / "record_demo.py"
)
assert SPEC and SPEC.loader
record_demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(record_demo)

URL = "https://store.example/products/pool"


def test_the_checked_in_urls_file_parses():
    path = Path(__file__).resolve().parents[2] / "demo" / "urls.yaml"
    record_demo.read_entries(yaml.safe_load(path.read_text(encoding="utf-8")))


def test_entries_default_to_a_rescan_of_the_proposed_size():
    entries = record_demo.read_entries([{"slug": "round-pool", "url": URL}])
    assert entries == [record_demo.DemoUrl("round-pool", URL, rescan=True, confirm=None)]


def test_an_entry_can_fix_the_confirmed_size_and_skip_the_rescan():
    raw = [{"slug": "pool", "url": URL, "rescan": False,
            "confirm": {"shape": "cylinder", "dims": {"diameter_mm": 3050, "height_mm": 760}}}]
    entry = record_demo.read_entries(raw)[0]
    assert entry.rescan is False
    assert entry.confirm == {"shape": "cylinder", "dims": {"diameter_mm": 3050.0, "height_mm": 760.0}}


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"slug": "x"}, "list"),
        ([{"slug": "Pool", "url": URL}], "slug"),
        ([{"slug": "pool", "url": "store.example/pool"}], "url"),
        ([{"slug": "pool", "url": URL}, {"slug": "pool", "url": URL}], "different"),
        ([{"slug": "pool", "url": URL, "confirm": {"shape": "cone"}}], "shape"),
    ],
)
def test_bad_entries_are_named(data, message):
    with pytest.raises(ValueError, match=message):
        record_demo.read_entries(data)


def test_an_empty_file_has_no_entries():
    assert record_demo.read_entries(None) == []


def test_the_proposed_size_becomes_the_confirm_body():
    proposed = {"shape": "box", "length_mm": 1200, "width_mm": 800.5, "height_mm": 750, "extra": 1}
    assert record_demo.confirm_body(proposed, "sofa") == {
        "shape": "box", "dims": {"length_mm": 1200.0, "width_mm": 800.5, "height_mm": 750.0},
    }


@pytest.mark.parametrize("dims", [None, {"shape": "box", "length_mm": 1200, "width_mm": None, "height_mm": 750},
                                  {"shape": "cylinder", "diameter_mm": 0, "height_mm": 760}])
def test_a_missing_side_asks_for_a_confirm_size(dims):
    with pytest.raises(ValueError):
        record_demo.confirm_body(dims, "sofa")


def test_the_saved_recording_is_what_replay_reads():
    start, confirm = record_demo.Capture(), record_demo.Capture()
    start.lines = [{"at_ms": 0, "line": {"type": "scan", "scan_id": "abc"}},
                   {"at_ms": 840, "line": {"type": "awaiting_confirmation", "scan_id": "abc"}}]
    confirm.lines = [{"at_ms": 5, "line": {"type": "done", "scan_id": "abc", "result_path": "/r/abc"}}]
    entry = record_demo.DemoUrl("round-pool", URL)
    parsed = parse_recording(record_demo.recording(entry, start, confirm, {"status": "done"}))
    assert parsed.scan_id == "demo-round-pool"
    assert [t.at_ms for t in parsed.start] == [0, 840]
    assert start.last["type"] == "awaiting_confirmation"


def test_georgian_text_prints_on_a_cp1252_console():
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp1252")  # a redirected Windows console
    record_demo.utf8_output(console)
    print("  parse_structured: Found “სასადილო მაგიდა GRIBSKOV”", file=console)
    console.flush()
    assert "სასადილო".encode() in raw.getvalue()


def test_a_failure_always_names_its_type():
    assert record_demo.failure_text(httpx.ReadTimeout("")) == "ReadTimeout"
    assert record_demo.failure_text(ValueError("bad slug")) == "ValueError: bad slug"


def test_status_polls_allow_a_slow_backend():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, json={"status": "done", "model_status": "ready"})

    async def poll() -> dict:
        async with httpx.AsyncClient(base_url="http://backend.test", transport=httpx.MockTransport(handler)) as client:
            return await record_demo.final_view(client, "abc", wait_s=1)

    assert asyncio.run(poll())["model_status"] == "ready"
    assert seen[0]["read"] == record_demo.POLL_TIMEOUT_S == 30.0  # not httpx's default 5 s
