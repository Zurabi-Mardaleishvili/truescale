"""Extended (unfolded) sizes: like packed sizes, never the Fit Box while a standard size can be found."""

import asyncio
import gzip
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.graph.build import compile_graph
from app.graph.nodes.parse import parse_without_dims
from app.graph.nodes.research import to_candidates
from app.llm.research import Research, ResearchCandidate, ResearchReport, ResearchRequest
from app.verify.assess import add_extended_notes, check_chosen, decide
from app.verify.rules import extended_check, is_extended
from tests.fakes import FakeWeb, page
from tests.test_graph import START, drive

FIXTURES = Path(__file__).resolve().parents[2] / "eval" / "fixtures"
HOFF = FIXTURES / "hoff_torri_table.html.gz"
HOFF_URL = "https://hoff.ru/catalog/kuhnya/obedennye_gruppy/kuhonnye_stoly/stol_razdvizhnoy_torri_id10159743/?articul=80627161"


@pytest.mark.parametrize(("label", "quote"), [
    ("page text", "Размер в разложенном виде (ШхВхГ): 110х75х80 см"),
    ("", "Стол в раздвинутом виде: 110 см"),
    ("", "Длина раздвинутого стола 160 см"),
    ("", "Диван в развёрнутом виде 200 x 160 см"),
    ("", "Length extended: 240 cm"),
    ("", "Unfolded: 200 x 160 cm"),
    ("", "Length with leaf: 210 cm"),
    ("", "Fully opened 180 cm"),
    ("", "გაშლილი ზომა: 200 სმ"),
    ("", "სიგრძე გაშლისას: 160 სმ"),
    ("extended size", "160 cm"),  # the label counts too
])
def test_extended_wording(label, quote):
    assert extended_check({"field": label, "evidence": quote}).kind == "extended"


@pytest.mark.parametrize("quote", [
    "Стол раздвижной Торри 80х75х80 см",   # the product type, not the size's state
    "Extendable dining table 160 x 90 cm",
    "Размер (ШхВхГ): 80х75х80 см",
    "Size: 120 x 80 cm",
])
def test_product_type_words_and_plain_sizes_are_not_extended(quote):
    assert extended_check({"field": "", "evidence": quote}).kind == "none"


@pytest.mark.parametrize("quote", ["Folded: 90 x 60 cm", "Размеры в сложенном виде 80 см", "დაკეცილი: 90 სმ", "Closed 120 cm"])
def test_standard_wording(quote):
    assert extended_check({"field": "", "evidence": quote}).kind == "standard"


def test_a_quote_with_both_kinds_goes_by_the_word_before_the_value():
    quote = "closed 120 cm, extended 160 cm"
    assert extended_check({"evidence": quote, "value_mm": 1600}).kind == "extended"
    assert extended_check({"evidence": quote, "value_mm": 1200}).kind == "standard"


# --- the decision ------------------------------------------------------------------------------------------


def cand(axis: str, mm: float, evidence: str, **extra) -> dict:
    return {"axis": axis, "value_mm": mm, "method": extra.pop("method", "regex"), "field": "page text",
            "evidence": evidence, "source_url": HOFF_URL, "chosen": extra.pop("chosen", True), **extra}


EXTENDED_QUOTE = "Размер в разложенном виде (ШхВхГ): 110х75х80 см"
STANDARD_QUOTE = "Размер (ШхВхГ): 80х75х80 см"
EXTENDED_BOX = {"shape": "box", "length_mm": 1100.0, "width_mm": 800.0, "height_mm": 750.0}


def extended_table() -> list[dict]:
    return [cand("width", 1100, EXTENDED_QUOTE), cand("height", 750, EXTENDED_QUOTE), cand("depth", 800, EXTENDED_QUOTE)]


def test_an_extended_size_is_rejected_while_research_can_look():
    cs = extended_table()
    d = decide(cs, EXTENDED_BOX, [], check_chosen(cs, {}, [], HOFF_URL), can_research=True)
    assert d.candidates[0]["rejected"].startswith("it looks like the extended size (“в разложенном”)")
    assert d.feedback is not None and "find the standard (folded) size" in d.feedback


def test_without_more_research_the_extended_size_stays_with_a_warning():
    cs = extended_table()
    d = decide(cs, EXTENDED_BOX, [], check_chosen(cs, {}, [], HOFF_URL), can_research=False)
    assert d.dims == EXTENDED_BOX and d.passed
    assert d.candidates[0]["warning"] == "may be the extended size (“в разложенном”)"
    assert d.score is not None and d.score.value == 0.5  # 0.80 − 0.30


def test_the_extended_size_becomes_a_note_on_the_standard_one():
    cs = [cand("width", 800, STANDARD_QUOTE), cand("height", 750, STANDARD_QUOTE),
          cand("width", 1100, EXTENDED_QUOTE, chosen=False), cand("height", 750, EXTENDED_QUOTE, chosen=False)]
    add_extended_notes(cs)
    assert cs[0]["note"] == "extended: 1100 mm" and "note" not in cs[1]  # the same height isn't a difference
    add_extended_notes(cs)
    assert cs[0]["note"] == "extended: 1100 mm"  # not repeated
    assert is_extended(cs[2]) and not is_extended(cs[0])


def test_a_research_note_about_the_extended_size_goes_on_every_side():
    found = ResearchCandidate.model_validate({
        "shape": "box", "dims": [{"axis": "width", "value_mm": 800}, {"axis": "height", "value_mm": 750}],
        "unit": "cm", "packed": False, "source_url": HOFF_URL, "evidence": STANDARD_QUOTE,
        "method": "store_page", "match": "exact", "note": "extended: length 1100 mm",
    })
    assert {c["axis"]: c.get("note") for c in to_candidates(found)} == {
        "width": "extended: length 1100 mm", "height": "extended: length 1100 mm"}


# --- regression: hoff_torri_table in --force-research mode -----------------------------------------------


def research_candidate(evidence: str, width: float) -> ResearchCandidate:
    return ResearchCandidate.model_validate({
        "shape": "box", "dims": [{"axis": "width", "value_mm": width}, {"axis": "height", "value_mm": 750},
                                 {"axis": "depth", "value_mm": 800}],
        "unit": "cm", "packed": False, "source_url": HOFF_URL, "evidence": evidence,
        "method": "store_page", "match": "exact", "note": "",
    })


@pytest.mark.skipif(not HOFF.exists(), reason="fixture missing")
def test_hoff_torri_table_force_research_rejects_the_extended_size_and_notes_it():
    """The research-only evaluation found 1100 × 800 × 750 mm, the table pulled out
    ("Размер в разложенном виде"); the verified size is 800 × 800 × 750 mm."""
    html = gzip.decompress(HOFF.read_bytes()).decode("utf-8")
    web = FakeWeb([page(html, url=HOFF_URL)])
    answers = iter([research_candidate(EXTENDED_QUOTE, 1100), research_candidate(STANDARD_QUOTE, 800)])

    def research(request: ResearchRequest) -> Research:
        found = next(answers)
        usage = {**request.usage, "llm_calls": request.usage["llm_calls"] + 1}
        return Research(usage=usage, outcome="found", report=ResearchReport(candidates=[found], summary="ok"))  # type: ignore[arg-type]

    web.research_result = research
    start = {**START, "url": HOFF_URL, "canonical_url": HOFF_URL}

    async def main():
        return await drive(compile_graph(InMemorySaver(), parse_without_dims), start, web)

    first = asyncio.run(main())
    assert [r.round for r in web.research_requests] == [1, 2]
    assert "it looks like the extended size" in (web.research_requests[1].feedback or "")
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "box", "length_mm": 800.0, "width_mm": 800.0, "height_mm": 750.0}
    evidence = first.interrupt["evidence"]
    rejected = [c for c in evidence if c.get("rejected")]
    assert {c["value_mm"] for c in rejected if c["axis"] == "width"} == {1100.0}
    width = next(c for c in evidence if c["axis"] == "width" and c.get("chosen"))
    assert width["value_mm"] == 800.0 and width["note"] == "extended: 1100 mm"
    assert first.interrupt["confidence"] == pytest.approx(0.7)  # the store's page read by AI, no warning left
