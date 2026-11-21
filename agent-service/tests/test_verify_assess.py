"""The verifier's decision (app/verify/assess.py), and the rules on every saved fixture."""

import gzip
import json
from pathlib import Path

import pytest

from app.graph.ingest import analyse_page, page_identity, run_rules
from app.tools.platforms import platform_product
from app.tools.urls import canonical_url, same_page_key
from app.verify.assess import actionable, apply_packed_verdict, apply_variant_verdict, check_candidate, check_chosen, decide, restore_soft_rejections
from app.verify.rules import identifiers

STORE = "https://shop.test/products/desk"
MAKER = "https://maker.test/w-100/specs"
FIXTURES = Path(__file__).resolve().parents[2] / "eval" / "fixtures"
BOX = {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0, "height_mm": 750.0}


def cand(axis: str, mm: float, evidence: str, url: str = STORE, method: str = "json-ld", **extra) -> dict:
    return {"axis": axis, "value_mm": mm, "method": method, "field": extra.pop("field", ""), "evidence": evidence,
            "source_url": url, "chosen": extra.pop("chosen", True), **extra}


def research(axis: str, mm: float, evidence: str, url: str = MAKER, **extra) -> dict:
    return cand(axis, mm, evidence, url, "research", source_kind=extra.pop("source_kind", "manufacturer_document"), **extra)


def table(url: str = MAKER, quote: str = "Table: 120 x 60 x 75 cm", **extra) -> list[dict]:
    return [research(a, v, quote, url, **extra) for a, v in (("width", 1200), ("depth", 600), ("height", 750))]


# --- check_candidate -----------------------------------------------------------------------------------


def test_a_good_external_candidate_has_no_problems():
    texts = {same_page_key(MAKER): "W-100 spec sheet. Table: 120 x 60 x 75 cm."}
    check = check_candidate(0, table()[0], texts, ["w100"], STORE)
    assert check.problems == [] and check.external and check.identifier == "match"
    assert check.base.value == 0.75


def test_a_quote_missing_from_its_source_text_is_a_problem():
    texts = {same_page_key(MAKER): "W-100 spec sheet. Table: 125 x 60 x 75 cm."}
    check = check_candidate(0, table()[0], texts, ["w100"], STORE)
    assert check.problems == [f"the quote “Table: 120 x 60 x 75 cm” is not in the text of {MAKER}"]


def test_structured_and_regex_quotes_are_not_text_checked():
    c = cand("width", 600, "60 см", method="json-ld")
    assert check_candidate(0, c, {same_page_key(STORE): "unrelated page text"}, [], STORE).problems == []


def test_a_value_not_in_its_quote_is_a_problem():
    check = check_candidate(0, research("height", 1092.2, '18"D x 30"W x 28"H'), {}, ["w100"], STORE)
    assert any("height 1092.2 mm is not a number of its quote" in p for p in check.problems)


def test_an_external_source_without_the_model_is_a_problem():
    texts = {same_page_key("https://other.test/p"): "Model W-200. Table: 120 x 60 x 75 cm."}
    check = check_candidate(0, table("https://other.test/p")[0], texts, ["w100"], STORE)
    assert check.identifier == "missing"
    assert check.problems == ["other.test doesn't name this product's model (w100)"]


def test_unknown_identifier_and_nearby_packed_words_go_to_the_judge():
    url = "https://other.test/p"
    texts = {same_page_key(url): "Shipping carton. Table: 120 x 60 x 75 cm. Ships in 2 days."}
    check = check_candidate(0, table(url)[0], texts, [], STORE)
    assert check.needs_variant_judge and check.needs_packed_judge and check.problems == []


def test_check_chosen_skips_unchosen_and_rejected():
    cs = [cand("width", 600, "60 cm"), cand("width", 650, "65 cm", chosen=False), cand("depth", 400, "40 cm", rejected="x")]
    assert [c.index for c in check_chosen(cs, {}, [], STORE)] == [0]


# --- judge verdicts ------------------------------------------------------------------------------------------


def test_variant_verdicts():
    def unknown():
        return check_candidate(0, table("https://other.test/p")[0], {}, [], STORE)

    yes, no, unclear = unknown(), unknown(), unknown()
    apply_variant_verdict(yes, "yes", "same model")
    apply_variant_verdict(no, "no", "this is the 160 cm version")
    apply_variant_verdict(unclear, None)
    assert yes.identifier == "judged_same" and yes.problems == [] and yes.base.value == 0.50
    assert no.problems == ["other.test describes a different product or variant (this is the 160 cm version)"]
    assert unclear.problems == ["couldn't confirm that other.test describes this exact product"]


def test_packed_verdicts():
    url = "https://other.test/p"
    texts = {same_page_key(url): "Shipping carton. Table: 120 x 60 x 75 cm."}
    for answer, kind in (("assembled", "assembled"), ("packed", "packed"), ("unclear", "unclear"), (None, "unclear")):
        check = check_candidate(0, table(url)[0], texts, ["w100"], STORE)
        apply_packed_verdict(check, answer)
        assert check.packed.kind == kind and check.packed.decided


# --- decide ---------------------------------------------------------------------------------------------------


def decision_for(candidates, dims=BOX, missing=(), texts=None, ids=("w100",), can_research=True, norms=None):
    checks = check_chosen(candidates, texts or {}, list(ids), STORE)
    return decide(candidates, dims, list(missing), checks, can_research, norms)


def test_a_clean_external_source_passes_with_its_base():
    d = decision_for(table())
    assert d.passed and d.feedback is None and d.dims == BOX and d.rejected == []
    assert d.score is not None and d.score.value == 0.75 and d.score.level == "medium"


def test_a_rejected_side_leaves_a_gap_and_feedback():
    cs = table()[:2] + [research("height", 1092.2, '18"D x 30"W x 28"H')]
    d = decision_for(cs)
    assert d.dims == {"shape": "box", "length_mm": 1200.0, "width_mm": 600.0} and d.missing == ["height_mm"]
    assert d.candidates[2]["rejected"].startswith("height 1092.2 mm is not a number of its quote")
    assert d.candidates[2]["chosen"] is False
    assert d.score is None and not d.passed
    assert d.feedback is not None and "Rejected height 1092.2 mm from maker.test" in d.feedback
    assert d.feedback.endswith("Still missing: height.")


def test_packed_size_is_rejected_while_research_can_still_look():
    packed = [cand("width", 650, "Package: 65 x 45 x 175 cm", method="regex"),
              cand("depth", 450, "Package: 65 x 45 x 175 cm", method="regex"),
              cand("height", 1750, "Package: 65 x 45 x 175 cm", method="regex")]
    dims = {"shape": "box", "length_mm": 650.0, "width_mm": 450.0, "height_mm": 1750.0}
    retry = decision_for(packed, dims, ids=())
    assert retry.dims is None and retry.feedback is not None
    assert "it looks like the packed size (“Package”)" in retry.feedback
    last = decision_for(packed, dims, ids=(), can_research=False)
    assert last.dims == dims and last.passed
    assert last.candidates[0]["warning"] == "may be the packed size (“Package”)"
    assert last.score is not None and last.score.value == 0.50  # 0.80 − 0.30


def test_conflicting_sources_lower_the_score():
    page = [cand("width", 1200, "120 cm"), cand("depth", 600, "60 cm"), cand("height", 750, "75 cm")]
    other = [research(a, v, "Table: 120 x 60 x 80 cm") for a, v in (("width", 1200), ("depth", 600), ("height", 800))]
    for c in other:
        c["chosen"] = False
    d = decision_for(page + other)
    assert [c.side for c in d.conflicts] == ["height"]
    assert d.score is not None and d.score.value == 0.60  # 0.90 − 0.30
    assert d.passed  # a warning, not a failure


def test_agreeing_sources_raise_the_score():
    page = [cand("width", 1200, "120 cm"), cand("depth", 600, "60 cm"), cand("height", 750, "75 cm")]
    other = [{**c, "chosen": False} for c in table()]
    d = decision_for(page + other)
    assert d.score is not None and d.score.value == 1.0  # 0.90 + 0.10


def test_norms_problems_cost_point_four():
    d = decision_for(table(), norms=["height 750 mm is above the usual 500 mm for a stool"])
    assert d.score is not None and d.score.value == 0.35
    assert "outside category norms: height 750 mm is above the usual 500 mm for a stool" in d.warnings


def test_no_dims_asks_research_for_the_manufacturer_sheet():
    d = decision_for([], dims=None, missing=["shape"])
    assert d.feedback is not None and d.feedback.startswith("No dimensions found yet")


def test_incomplete_dims_name_the_gap():
    d = decision_for([cand("diameter", 200, "Ø 20 cm")], dims={"shape": "cylinder", "diameter_mm": 200.0}, missing=["height_mm"])
    assert d.feedback == "Still missing: height." and d.score is None


# --- the rules on every saved fixture ----------------------------------------------------------------------------


def fixture_candidates(name: str) -> tuple[list[dict], dict[str, str], list[str], str]:
    meta = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    url = meta.get("final_url") or meta["url"]
    html = gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")
    api = FIXTURES / f"{name}.api.json"
    analysis = analyse_page(html, url)
    payload = analysis.embedded if analysis.embedded is not None else (json.loads(api.read_text(encoding="utf-8")) if api.exists() else None)
    platform = platform_product(analysis.platform, payload, url) if analysis.platform and payload else None
    page_url = canonical_url(url)
    candidates = run_rules(analysis, platform).candidates(page_url)
    ids = identifiers(page_identity(analysis, platform), analysis.product.name)
    return candidates, {same_page_key(page_url): analysis.text}, ids, url  # type: ignore[return-value]


NAMES = sorted(p.name.removesuffix(".html.gz") for p in FIXTURES.glob("*.html.gz"))


@pytest.mark.parametrize("name", NAMES)
def test_rules_accept_what_the_parsers_read_from_every_fixture(name):
    candidates, texts, ids, url = fixture_candidates(name)
    for check in check_chosen(candidates, texts, ids, url):
        assert check.problems == [], (name, check.candidate)


def test_restore_brings_back_packed_and_extended_sizes_rejected_only_for_research():
    packed = "it looks like the packed size (“Package”)"
    extended = "it looks like the extended size (“в разложенном”); find the standard (folded) size"
    cs = [cand("width", 650, "Package: 65 x 45 cm", method="regex", chosen=False, rejected=packed),
          cand("depth", 450, "Package: 65 x 45 cm", method="regex", chosen=False, rejected=packed),
          cand("height", 750, "75 cm", method="regex", chosen=False, rejected="height 750 mm is not a number of its quote"),
          cand("height", 1100, "Высота в разложенном виде: 110 см", method="research", chosen=False, rejected=extended)]
    restored = restore_soft_rejections(cs)
    assert restored is not None and restored.kinds == ["packed", "extended"]
    assert [c.get("chosen") for c in restored.candidates] == [True, True, False, True]
    assert "rejected" in restored.candidates[2] and "rejected" not in restored.candidates[3]  # hard rejections stay
    assert restored.dims == {"shape": "box", "length_mm": 650.0, "width_mm": 450.0, "height_mm": 1100.0}
    assert restored.missing == []
    assert restore_soft_rejections([cand("width", 600, "60 cm")]) is None


def test_actionable_means_something_research_can_fix():
    clean = check_chosen(table(), {}, ["w100"], STORE)
    assert not actionable(clean, True)
    misquoted = check_chosen([research("height", 1092.2, '18"D x 30"W x 28"H')], {}, ["w100"], STORE)
    assert actionable(misquoted, True) and actionable(misquoted, False)
    packed = check_chosen([cand("height", 1750, "Package: 175 cm", method="regex")], {}, [], STORE)
    assert actionable(packed, True) and not actionable(packed, False)  # packed: only while research can look


def test_a_source_the_judge_only_couldnt_confirm_is_not_sent_back_but_offered_to_the_user():
    def unknown(candidates):
        return check_chosen(candidates, {}, [], STORE)

    unclear = unknown(table("https://other.test/p"))
    for check in unclear:
        apply_variant_verdict(check, "unclear", "colour not stated")
    assert not actionable(unclear, True)  # nothing specific for research to fix
    d = decide(table("https://other.test/p"), BOX, [], unclear, False)
    assert d.dims is None and all(c["to_check"] and not c["chosen"] for c in d.candidates)
    assert all(c["rejected"] == "couldn't confirm that other.test describes this exact product" for c in d.candidates)

    other = unknown(table("https://other.test/p"))
    for check in other:
        apply_variant_verdict(check, "no", "the 160 cm version")
    assert actionable(other, True)
    assert not any(c.get("to_check") for c in decide(table("https://other.test/p"), BOX, [], other, True).candidates)


def test_an_unconfirmed_source_that_also_misquotes_is_still_sent_back():
    url = "https://other.test/p"
    checks = check_chosen([research("height", 1092.2, '18"D x 30"W x 28"H', url)], {}, [], STORE)
    apply_variant_verdict(checks[0], None)
    assert actionable(checks, True)
    d = decide([research("height", 1092.2, '18"D x 30"W x 28"H', url)], None, ["shape"], checks, True)
    assert "to_check" not in d.candidates[0]
