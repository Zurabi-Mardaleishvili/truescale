"""Appliance depths: body depth first, the depth with the door as a note (app/tools/door_depth.py)."""

import gzip
import json
from pathlib import Path

import pytest

from app.graph.ingest import Selection, add_structured, analyse_page, run_rules
from app.graph.nodes.research import to_candidates
from app.llm.research import ResearchCandidate
from app.tools.door_depth import door_note, with_door
from app.tools.jsonld import Dimension

FIXTURES = Path(__file__).resolve().parents[2] / "eval" / "fixtures"


@pytest.mark.parametrize(("label", "quote"), [
    ("additionalProperty: Глубина с люком", "52.5 см"),
    ("Глубина с открытой дверцей", "110 см"),
    ("Depth with door open", "1100 mm"),
    ("Depth (incl. handles)", "68 cm"),
    ("სიღრმე კარით", "65 სმ"),
    ("depth", "Depth including the door: 65 cm"),
])
def test_door_depths(label, quote):
    assert with_door("depth", label, quote)


@pytest.mark.parametrize(("axis", "label", "quote"), [
    ("depth", "additionalProperty: Глубина", "45 см"),
    ("depth", "სიღრმე", "60 სმ"),
    ("depth", "კარადის სიღრმე", "60 სმ"),       # კარადა is a wardrobe, not a door
    ("height", "Высота с дверцей", "185 см"),   # only depths
    ("depth", "Indoor depth", "45 cm"),
])
def test_not_door_depths(axis, label, quote):
    assert not with_door(axis, label, quote)


def test_door_note():
    assert door_note(525.0) == "with the door: 525 mm" and door_note(612.34) == "with the door: 612.3 mm"


def dim(axis: str, mm: float, label: str, raw: str) -> Dimension:
    return Dimension(axis, mm, "json-ld", f"additionalProperty: {label}", raw)  # type: ignore[arg-type]


@pytest.mark.parametrize("order", [0, 1])
def test_body_depth_is_chosen_and_the_door_depth_becomes_a_note(order):
    body, door = dim("depth", 450, "Глубина", "45 см"), dim("depth", 525, "Глубина с люком", "52.5 см")
    selection = Selection()
    add_structured(selection, [body, door] if order == 0 else [door, body])
    assert selection.values["depth"].value_mm == 450 and selection.values["depth"].note == "with the door: 525 mm"
    assert ("decision", "Using the body depth 450 mm; with the door: 525 mm") in selection.notes
    assert not any(kind == "warning" for kind, _ in selection.notes)  # not a conflict
    by_value = {c["value_mm"]: c for c in selection.candidates("https://shop.test/p")}
    assert by_value[450]["chosen"] and by_value[450]["note"] == "with the door: 525 mm"
    assert not by_value[525]["chosen"] and "note" not in by_value[525]


def test_a_door_depth_alone_is_still_used():
    selection = Selection()
    add_structured(selection, [dim("depth", 525, "Глубина с люком", "52.5 см")])
    assert selection.values["depth"].value_mm == 525 and selection.values["depth"].note is None


def test_research_note_goes_on_the_depth_only():
    found = ResearchCandidate.model_validate({
        "shape": "box", "dims": [{"axis": "width", "value_mm": 600}, {"axis": "depth", "value_mm": 450}],
        "unit": "cm", "packed": False, "source_url": "https://maker.test/ww70", "evidence": "Width 60 cm, depth 45 cm",
        "method": "manufacturer_page", "match": "exact", "note": "with the door: 525 mm",
    })
    notes = {c["axis"]: c.get("note") for c in to_candidates(found)}
    assert notes == {"width": None, "depth": "with the door: 525 mm"}


@pytest.mark.skipif(not (FIXTURES / "onliner_samsung_washer.html.gz").exists(), reason="fixture missing")
def test_onliner_washer_uses_the_body_depth():
    meta = json.loads((FIXTURES / "onliner_samsung_washer.json").read_text(encoding="utf-8"))
    url = meta.get("final_url") or meta["url"]
    html = gzip.decompress((FIXTURES / "onliner_samsung_washer.html.gz").read_bytes()).decode("utf-8")
    selection = run_rules(analyse_page(html, url), None)
    assert selection.mm() == {"width": 600.0, "depth": 450.0, "height": 850.0}
    assert selection.values["depth"].note == "with the door: 525 mm"
