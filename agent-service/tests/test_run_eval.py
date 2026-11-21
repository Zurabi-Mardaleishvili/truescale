"""The evaluation runner's pure parts (eval/run_eval.py): inputs, path, errors, totals, report."""

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("run_eval", Path(__file__).resolve().parents[2] / "eval" / "run_eval.py")
assert SPEC and SPEC.loader
run_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_eval)

BOX = {"shape": "box", "length_mm": 600.0, "width_mm": 450.0, "height_mm": 850.0}
TRUTH = {"width": 600, "depth": 450, "height": 850}


def result(dims=BOX, truth=TRUTH, shape="box", **kw):
    r = run_eval.ScanResult("washer", "https://shop.test/w", expected_shape=shape if truth else None,
                            expected_mm=truth, dims=dims, **kw)
    if truth:
        r.rows = run_eval.error_rows(dims, shape, truth)
    return r


def test_read_urls_skips_comments_and_blanks():
    text = "# header\n\nalta_fridge https://alta.ge/x\n  # indented comment\nbad_line\nikea https://ikea.com/y  \n"
    assert run_eval.read_urls(text) == [run_eval.EvalUrl("alta_fridge", "https://alta.ge/x"),
                                        run_eval.EvalUrl("ikea", "https://ikea.com/y")]


def test_the_real_url_list_parses_and_every_url_has_a_fixture():
    root = Path(__file__).resolve().parents[2] / "eval"
    urls = run_eval.read_urls((root / "urls.txt").read_text(encoding="utf-8"))
    assert len(urls) >= 20 and len({u.name for u in urls}) == len(urls)
    assert all((root / "fixtures" / f"{u.name}.html.gz").exists() for u in urls)


def test_verified_needs_the_flag_dims_and_shape():
    expected = {"a": {"verified": True, "shape": "box", "dims_mm": {"width": 1}},
                "b": {"verified": False, "shape": "box", "dims_mm": {"width": 1}},
                "c": {"verified": True, "shape": None, "dims_mm": {}}}
    assert run_eval.verified(expected, "a") is not None
    assert run_eval.verified(expected, "b") is None and run_eval.verified(expected, "c") is None
    assert run_eval.verified(expected, "missing") is None


@pytest.mark.parametrize(("methods", "cost", "rounds", "path"), [
    (["json-ld"] * 3, {}, 0, "JSON-LD"),
    (["shopify", "regex"], {}, 0, "platform + regex"),
    (["llm"], {"parse_structured": 0.0004}, 0, "Haiku (AI: Haiku)"),
    (["research"] * 3, {"parse_structured": 0.0004, "research_agent": 0.05}, 1, "research (AI: Haiku, research)"),
    (["shopify", "research"], {"research_agent": 0.08, "verifier": 0.002}, 2, "platform + research (AI: research ×2, judge)"),
    ([], {"research_agent": 0.03}, 1, "nothing (AI: research)"),
    ([], {}, 0, "nothing"),
])
def test_path_taken(methods, cost, rounds, path):
    assert run_eval.path_taken(methods, cost, rounds) == path


def test_within_uses_the_worst_side():
    exact = result()
    assert exact.worst_pct == 0 and exact.within(2) and exact.within(5)
    off = result({**BOX, "height_mm": 880.0})  # +3.5%
    assert off.worst_pct == pytest.approx(3.5) and not off.within(2) and off.within(5)


def test_an_incomplete_fit_box_never_counts_even_if_the_verified_sides_match():
    pot = result({"shape": "cylinder", "diameter_mm": 200.0}, truth={"diameter": 200}, shape="cylinder", missing=["height_mm"])
    assert pot.rows[0]["error_mm"] == 0 and not pot.within(2) and pot.worst_pct is None


def test_missing_sides_wrong_shapes_and_nothing_found_never_count():
    assert not result({"shape": "box", "length_mm": 600.0, "width_mm": 450.0}).within(5)
    assert not result({"shape": "cylinder", "diameter_mm": 600.0, "height_mm": 850.0}).within(5)
    assert not result(None).within(5) and result(None).worst_pct is None


def test_unverified_scans_are_not_scored():
    r = result(truth=None)
    assert not r.scored and r.worst_pct is None and run_eval.errors_text(r) == "–" and run_eval.verdict(r) == ""


def test_totals():
    results = [
        result(cost_usd=0.0, llm_calls=0),                              # within 2%, no AI
        result({**BOX, "height_mm": 880.0}, cost_usd=0.05, llm_calls=2),  # within 5%
        result(None, cost_usd=0.03, llm_calls=1),                       # nothing found
        result(truth=None, cost_usd=0.02, llm_calls=1),                 # not verified
        run_eval.ScanResult("late", "https://x.test", status="skipped"),
    ]
    t = run_eval.totals(results)
    assert (t.scans, t.scored, t.skipped, t.errors) == (4, 3, 1, 0)
    assert t.within == {2.0: 1, 5.0: 2}
    assert t.no_ai == 1 and t.total_cost == pytest.approx(0.10) and t.avg_cost == pytest.approx(0.025)
    assert t.share(1, 3) == "1/3 (33%)" and t.share(0, 0) == "–"


def test_report_texts():
    r = result({**BOX, "height_mm": 880.0}, path="JSON-LD", confidence=0.9, level="high", cost_usd=0.0, seconds=1.2)
    assert run_eval.expected_text(r) == "W 600 × D 450 × H 850 (box)"
    assert run_eval.found_text(r) == "600 × 450 × 880 mm (box)"
    assert run_eval.errors_text(r) == "L +0 mm (+0%), S +0 mm (+0%), H +30 mm (+3.5%)"
    assert run_eval.verdict(r) == "≤5%"
    partial = result({"shape": "cylinder", "diameter_mm": 200.0}, truth={"diameter": 200}, shape="cylinder",
                     missing=["height_mm"])
    assert run_eval.found_text(partial) == "diameter 200 (missing height)"
    assert run_eval.expected_text(partial) == "Ø 200 (cylinder)"
    wrong = result({"shape": "cylinder", "diameter_mm": 600.0, "height_mm": 850.0})
    assert run_eval.errors_text(wrong).startswith("shape cylinder; ")


def test_render_markdown_has_totals_and_one_row_per_url():
    results = [result(path="JSON-LD", confidence=0.9, level="high"), result(None, path="nothing (AI: research)", cost_usd=0.04)]
    md = run_eval.render_markdown(results, "2026-11-22", 1.0, 42.0)
    assert md.startswith("# Evaluation run 2026-11-22")
    assert "- Within 2% of the verified size: **1/2 (50%)**" in md
    assert "- Total cost: $0.0400" in md and "- Average cost per scan: $0.0200" in md
    assert md.count("\n| 1 | washer |") == 1 and md.count("\n| 2 | washer |") == 1


def test_result_path_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(run_eval, "RESULTS", tmp_path)
    assert run_eval.result_path("2026-11-22").name == "2026-11-22.md"
    (tmp_path / "2026-11-22.md").write_text("x")
    (tmp_path / "2026-11-22-2.md").write_text("x")
    assert run_eval.result_path("2026-11-22").name == "2026-11-22-3.md"


def test_totals_count_not_found_wrong_and_own_site_answers():
    results = [
        result(),                                                       # right
        result({**BOX, "height_mm": 1000.0}, own_site=True),            # wrong: +17.6%
        result({"shape": "cylinder", "diameter_mm": 600.0, "height_mm": 850.0}),  # wrong shape
        result({"shape": "box", "length_mm": 600.0, "width_mm": 450.0}, missing=["height_mm"]),  # not found
        result(None),                                                   # not found
    ]
    t = run_eval.totals(results)
    assert t.not_found == 2 and t.wrong == ("washer", "washer") and t.own_site == 1
    md = run_eval.render_markdown(results, "2026-11-22", 1.5, 10.0, force=True)
    assert "(research only: the page's sizes ignored, render_page off)" in md
    assert "- Not found (no complete Fit Box): 2/5 (40%)" in md
    assert "- Wrong (a complete Fit Box more than 5% off, or the wrong shape): 2/5 (40%)" in md
    assert "- Answers read from the store's own site, right or wrong: 1/5 (20%)" in md
    assert "## Wrong answers" in md and "H +150 mm (+17.6%)" in md and "washer (store's own site)" in md


def test_a_right_answer_is_never_wrong():
    assert not result().wrong and not result(None).wrong and not result(truth=None).wrong


def test_force_report_splits_correct_answers_by_source():
    results = [
        result(own_site=True),                      # right, from the store's own page
        result(),                                   # right, from another site
        result({**BOX, "height_mm": 1000.0}, own_site=True),  # wrong, own page
        result(None),                               # not found
    ]
    t = run_eval.totals(results)
    assert (t.correct_own_site, t.correct_other_site) == (1, 1)
    md = run_eval.render_markdown(results, "2026-11-22", 1.5, 10.0, force=True)
    assert "- Correct (within 5%) from the store's own page: 1/4 (25%)" in md
    assert "- Correct (within 5%) from another site: 1/4 (25%)" in md
    assert "- Answers read from the store's own site, right or wrong: 2/4 (50%)" in md
    assert "from the store's own page" not in run_eval.render_markdown(results, "2026-11-22", 1.5, 10.0)
