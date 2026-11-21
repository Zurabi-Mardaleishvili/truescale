"""The computed confidence (app/verify/confidence.py, plan 3.5)."""

import pytest

from app.verify.confidence import Base, level, score, source_base


@pytest.mark.parametrize(("args", "value"), [
    (("shopify",), 0.90), (("woocommerce",), 0.90), (("json-ld",), 0.90), (("microdata",), 0.90), (("opengraph",), 0.90),
    (("regex",), 0.80),
    (("llm",), 0.70),
    (("research", False, "store_page"), 0.70),                         # the store's own page, read by the agent
    (("research", False, "manufacturer_page"), 0.70),                  # IKEA: store and maker are one site
    (("research", True, "manufacturer_document", "match"), 0.75),
    (("research", True, "manufacturer_page", "match"), 0.75),
    (("research", True, "retailer_page", "match"), 0.60),
    (("research", True, "other", "match"), 0.60),
    (("research", True, "retailer_page", "judged_same"), 0.50),
    (("research", True, "manufacturer_document", "unknown"), 0.50),    # never used, but never above the table
])
def test_base_per_source(args, value):
    assert source_base(*args).value == value


def test_the_weakest_source_sets_the_base():
    s = score([Base(0.90, "structured"), Base(0.80, "regex")])
    assert s.value == 0.80 and s.parts[0] == ("base: regex", 0.80)


@pytest.mark.parametrize(("kwargs", "value"), [
    ({}, 0.75),
    ({"agreed": True}, 0.85),
    ({"warned": True}, 0.45),
    ({"outside_norms": True}, 0.35),
    ({"agreed": True, "warned": True}, 0.55),
    ({"warned": True, "outside_norms": True}, 0.05),
])
def test_adjustments(kwargs, value):
    assert score([Base(0.75, "maker")], **kwargs).value == pytest.approx(value)


def test_score_is_clamped():
    assert score([Base(0.50, "x")], warned=True, outside_norms=True).value == 0.0
    assert score([Base(0.95, "x")], agreed=True).value == 1.0


@pytest.mark.parametrize(("value", "expected"), [
    (1.0, "high"), (0.85, "high"), (0.84, "medium"), (0.60, "medium"), (0.59, "low"), (0.0, "low"),
])
def test_level(value, expected):
    assert level(value) == expected


def test_score_explains_itself():
    s = score([Base(0.90, "the store's structured data")], agreed=True, warned=True)
    assert s.value == 0.70 and s.level == "medium"
    assert s.explain() == ("base: the store's structured data 0.90, two independent sources agree +0.10, "
                           "verifier warning -0.30")


def test_no_sources_is_an_unknown_base():
    assert score([]).value == 0.50
