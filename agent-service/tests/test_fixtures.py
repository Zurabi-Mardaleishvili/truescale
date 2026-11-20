"""Saved store pages in eval/fixtures/ (plan section 9: the evaluation set).

Each fixture is <name>.html.gz (raw HTML), <name>.json (fetch details and "found",
a snapshot of what the deterministic pipeline reads), an optional <name>.api.json
(the platform API answer) and an entry in expected.yaml (the hand-verified size).
Add fixtures with: uv run python ../scripts/save_fixture.py <name> <url>
"""

import gzip
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.graph.ingest import offline_result

FIXTURES = Path(__file__).resolve().parents[2] / "eval" / "fixtures"
EXPECTED = FIXTURES / "expected.yaml"
SHAPE_AXES = {"box": {"width", "depth", "length", "height"}, "cylinder": {"diameter", "height"}}


def fixture_names() -> list[str]:
    return sorted(
        p.stem for p in FIXTURES.glob("*.json")
        if not p.name.endswith(".api.json") and (FIXTURES / f"{p.stem}.html.gz").exists()
    )


def expected() -> dict[str, dict[str, Any]]:
    return yaml.safe_load(EXPECTED.read_text(encoding="utf-8")) or {} if EXPECTED.exists() else {}


def test_every_fixture_has_its_files_and_an_expected_entry():
    metas = sorted(p.stem for p in FIXTURES.glob("*.json") if not p.name.endswith(".api.json"))
    assert metas == fixture_names(), "every .json needs a matching .html.gz"
    assert sorted(expected()) == fixture_names(), "expected.yaml and the fixtures must list the same names"


@pytest.mark.parametrize("name", sorted(expected()))
def test_expected_entries_are_well_formed(name):
    entry = expected()[name]
    assert isinstance(entry["verified"], bool)
    if entry["verified"]:
        assert entry["shape"] in SHAPE_AXES, "a verified entry needs shape: box or cylinder"
        dims = entry["dims_mm"] or {}
        assert dims and set(dims) <= SHAPE_AXES[entry["shape"]], f"{entry['shape']} sides: {SHAPE_AXES[entry['shape']]}"
        assert all(isinstance(v, (int, float)) and v > 0 for v in dims.values())


def test_unverified_entries():
    unverified = [name for name, entry in expected().items() if not entry["verified"]]
    if unverified:
        pytest.skip(f"check against the live page, then set verified: true: {', '.join(unverified)}")


@pytest.mark.skipif(not fixture_names(), reason="no fixtures in eval/fixtures yet")
@pytest.mark.parametrize("name", fixture_names())
def test_pipeline_still_reads_the_same(name):
    """A regression snapshot. After a deliberate parser change: save_fixture.py <name> <url> --offline."""
    meta = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    html = gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")
    api = FIXTURES / f"{name}.api.json"
    payload = json.loads(api.read_text(encoding="utf-8")) if api.exists() else None
    assert offline_result(html, meta["final_url"], payload) == meta["found"]
