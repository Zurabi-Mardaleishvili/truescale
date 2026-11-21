"""Dimension values → candidates and a Fit Box; retries for the graph's network calls."""

import asyncio

import pytest

from app.graph import retry
from app.graph.dims import compare_dims, assemble_dims, candidates_from, describe_dims, describe_partial, first_values, same_dims
from app.graph.retry import RetryableStatus, is_retryable, is_retryable_store_fetch, retryable_status, with_retries
from app.storage.supabase import StorageError
from app.tools.jsonld import Dimension, ProductData
from app.tools.safe_fetch import FetchError, FetchTimeout


def dim(axis: str, mm: float) -> Dimension:
    return Dimension(axis, mm, "json-ld", axis, f"{mm / 10:g} cm")  # type: ignore[arg-type]


# --- assemble_dims -----------------------------------------------------------


def test_box_from_width_depth_height():
    assert assemble_dims({"width": 600, "depth": 425, "height": 1700}) == (
        {"shape": "box", "length_mm": 600, "width_mm": 425, "height_mm": 1700}, [],
    )


def test_box_from_length_and_width():
    dims, missing = assemble_dims({"length": 1200, "width": 600, "height": 750})
    assert dims == {"shape": "box", "length_mm": 600, "width_mm": 1200, "height_mm": 750}
    assert missing == []


def test_diameter_makes_a_cylinder():
    assert assemble_dims({"diameter": 3050, "height": 760, "width": 3050}) == (
        {"shape": "cylinder", "diameter_mm": 3050, "height_mm": 760}, [],
    )


@pytest.mark.parametrize("values,dims,missing", [
    ({"diameter": 200}, {"shape": "cylinder", "diameter_mm": 200}, ["height_mm"]),  # the pot
    ({"width": 600, "depth": 425}, {"shape": "box", "length_mm": 600, "width_mm": 425}, ["height_mm"]),
    ({"width": 600, "height": 1700}, {"shape": "box", "length_mm": 600, "height_mm": 1700}, ["width_mm"]),
    ({"depth": 425}, {"shape": "box", "length_mm": 425}, ["width_mm", "height_mm"]),
    ({"height": 1700}, {"height_mm": 1700}, ["shape"]),  # box or cylinder? the user decides
    ({}, None, ["shape"]),
])
def test_partial_values_report_what_is_missing(values, dims, missing):
    assert assemble_dims(values) == (dims, missing)


def test_describe_partial():
    assert describe_partial({"shape": "cylinder", "diameter_mm": 200.0}, ["height_mm"]) == (
        "Found diameter 200 mm (cylinder); missing height"
    )
    assert describe_partial({"height_mm": 1700.0}, ["shape"]) == "Found height 1700 mm; missing shape"
    assert describe_partial(None, ["shape"]) == "No dimensions found"


def test_first_values_keeps_the_first_and_flags_conflicts():
    values, conflicts = first_values([dim("width", 600), dim("width", 600), dim("width", 650), dim("height", 1700)])
    assert values == {"width": 600, "height": 1700}
    assert conflicts == ["width"]


def test_candidates_carry_their_evidence():
    product = ProductData(dimensions=[dim("height", 1700)])
    (candidate,) = candidates_from(product, "https://shop.test/p")
    assert candidate == {
        "axis": "height", "value_mm": 1700, "method": "json-ld", "field": "height",
        "evidence": "170 cm", "source_url": "https://shop.test/p", "chosen": False,
    }


def test_describe_dims():
    assert describe_dims({"shape": "box", "length_mm": 600.0, "width_mm": 425.5, "height_mm": 1700}) == (
        "600 × 425.5 × 1700 mm (box)"
    )
    assert describe_dims({"shape": "cylinder", "diameter_mm": 200, "height_mm": 120}) == "⌀200 × 120 mm (cylinder)"


def test_same_dims():
    box = {"shape": "box", "length_mm": 600, "width_mm": 425, "height_mm": 1700}
    assert same_dims(box, {**box, "height_mm": 1700.4})
    assert not same_dims(box, {**box, "height_mm": 1701})
    assert not same_dims(box, {"shape": "cylinder", "diameter_mm": 600, "height_mm": 1700})
    assert not same_dims(box, None)


# --- retries -----------------------------------------------------------------


@pytest.mark.parametrize("status,expected", [(429, True), (500, True), (503, True), (403, False), (404, False), (200, False)])
def test_retryable_status(status, expected):
    assert retryable_status(status) is expected


@pytest.mark.parametrize("exc,expected", [
    (RetryableStatus(503), True),
    (FetchTimeout("slow"), True),
    (FetchError("too large"), False),
    (StorageError("in transit"), True),
    (StorageError("HTTP 502", status=502), True),
    (StorageError("HTTP 400", status=400), False),
    (ValueError("bug"), False),
])
def test_is_retryable(exc, expected):
    assert is_retryable(exc) is expected


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(retry, "BASE_DELAY_S", 0.0)


@pytest.mark.parametrize("exc,expected", [
    (FetchTimeout("slow"), True),
    (RetryableStatus(503), True),
    (RetryableStatus(429), False),  # stores keep blocking: go to the fallback instead
    (FetchError("403"), False),
    (StorageError("in transit"), False),
])
def test_is_retryable_store_fetch(exc, expected):
    assert is_retryable_store_fetch(exc) is expected


def _flaky(failures: list[Exception]):
    calls = {"n": 0}

    async def call():
        calls["n"] += 1
        if failures:
            raise failures.pop(0)
        return "ok"

    return call, calls


def test_with_retries_retries_then_succeeds(no_backoff):
    call, calls = _flaky([RetryableStatus(503), FetchTimeout("slow")])
    reported: list[int] = []
    assert asyncio.run(with_retries(call, lambda attempt, exc: reported.append(attempt))) == "ok"
    assert calls["n"] == 3 and reported == [1, 2]


def test_with_retries_stops_at_three_attempts(no_backoff):
    call, calls = _flaky([RetryableStatus(503)] * 5)
    with pytest.raises(RetryableStatus):
        asyncio.run(with_retries(call, lambda *_: None))
    assert calls["n"] == 3


def test_with_retries_never_retries_other_errors(no_backoff):
    call, calls = _flaky([FetchError("403")])
    with pytest.raises(FetchError):
        asyncio.run(with_retries(call, lambda *_: None))
    assert calls["n"] == 1


def test_backoff_grows_with_jitter():
    for attempt, base in ((1, 0.5), (2, 1.0), (3, 2.0)):
        delays = [retry.backoff_s(attempt, 0.5) for _ in range(50)]
        assert all(0.5 * base <= d <= 1.5 * base for d in delays)


def test_with_retries_uses_the_given_policy_and_attempts(no_backoff):
    call, calls = _flaky([FetchTimeout("slow")] * 5)
    with pytest.raises(FetchTimeout):
        asyncio.run(with_retries(call, lambda *_: None, attempts=2, retryable=is_retryable_store_fetch))
    assert calls["n"] == 2
    call, calls = _flaky([RetryableStatus(429)])
    with pytest.raises(RetryableStatus):
        asyncio.run(with_retries(call, lambda *_: None, attempts=2, retryable=is_retryable_store_fetch))
    assert calls["n"] == 1


# --- compare_dims (eval against expected.yaml) ------------------------------------------------------


def test_compare_box_matches_sides_by_length_not_by_name():
    found = {"shape": "box", "length_mm": 600.0, "width_mm": 660.0, "height_mm": 1850.0}
    rows = compare_dims(found, "box", {"height": 1853, "width": 595, "depth": 658})
    assert [(r.name, r.expected_mm, r.found_mm) for r in rows] == [
        ("longer side", 658, 660.0), ("shorter side", 595, 600.0), ("height", 1853, 1850.0),
    ]
    assert rows[0].error_mm == 2.0 and rows[0].error_pct == 0.3
    assert rows[2].error_mm == -3.0 and rows[2].error_pct == -0.2


def test_compare_reports_missing_sides():
    rows = compare_dims({"shape": "box", "length_mm": 500.0, "width_mm": 400.0}, "box", {"width": 500, "depth": 400, "height": 800})
    assert rows[-1].name == "height" and rows[-1].found_mm is None and rows[-1].error_mm is None and rows[-1].error_pct is None
    assert [r.found_mm for r in compare_dims(None, "box", {"width": 1, "depth": 1})] == [None, None]


def test_compare_cylinder_and_shape_mismatch():
    rows = compare_dims({"shape": "cylinder", "diameter_mm": 1190.0, "height_mm": 750.0}, "cylinder", {"diameter": 1200, "height": 750})
    assert [(r.name, r.error_mm) for r in rows] == [("diameter", -10.0), ("height", 0.0)]
    # a box found for a round table: its longer side stands in for the diameter
    rows = compare_dims({"shape": "box", "length_mm": 1200.0, "width_mm": 1200.0, "height_mm": 750.0}, "cylinder", {"diameter": 1200})
    assert rows[0].found_mm == 1200.0
    # a cylinder found for a box: the diameter is both horizontal sides
    rows = compare_dims({"shape": "cylinder", "diameter_mm": 550.0, "height_mm": 450.0}, "box", {"length": 549.275, "width": 549.275})
    assert [r.found_mm for r in rows] == [550.0, 550.0]
