"""Structured-data extraction on saved store pages in eval/fixtures/.

Each <name>.html.gz (raw HTML, UTF-8) has a <name>.json with the expected result.
Add fixtures with: uv run python ../scripts/save_fixture.py <name> <url>
"""

import gzip
import json
from pathlib import Path

import pytest

from app.tools.jsonld import extract_product

FIXTURES = Path(__file__).resolve().parents[2] / "eval" / "fixtures"
TOLERANCE_MM = 1.0


def fixture_names() -> list[str]:
    return sorted(p.stem for p in FIXTURES.glob("*.json") if (FIXTURES / f"{p.stem}.html.gz").exists())


def read_html(name: str) -> str:
    return gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")


def test_every_fixture_has_html_and_is_verified():
    jsons = sorted(p.stem for p in FIXTURES.glob("*.json"))
    assert jsons == fixture_names(), "every .json needs a matching .html.gz"
    unverified = [n for n in jsons if not json.loads((FIXTURES / f"{n}.json").read_text(encoding="utf-8"))["verified"]]
    assert unverified == [], f"check these against the page, then set verified: true: {unverified}"


@pytest.mark.skipif(not fixture_names(), reason="no fixtures in eval/fixtures yet")
@pytest.mark.parametrize("name", fixture_names())
def test_fixture(name):
    meta = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    html = read_html(name)
    expected = meta["expected"]

    product = extract_product(html, meta["final_url"])

    assert product.name == expected["name"]
    assert product.identity() == expected["identity"]
    found = {d.axis: d.value_mm for d in product.dimensions}
    assert found.keys() == expected["dimensions_mm"].keys()
    for axis, mm in expected["dimensions_mm"].items():
        assert found[axis] == pytest.approx(mm, abs=TOLERANCE_MM), axis
