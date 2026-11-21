"""The verifier's deterministic rules (app/verify/rules.py, plan 3.4)."""

import pytest

from app.verify.rules import (
    CategoryNorm,
    PackedCheck,
    agree,
    canonical_unit,
    conflicts,
    context_around,
    conversion,
    corroborated,
    identifier_check,
    identifiers,
    is_external,
    norm_id,
    normalise,
    norms_check,
    numbers_in,
    packed_check,
    quote_in_source,
    quote_units,
    source_sizes,
    stated_in,
)

STORE = "https://shop.test/products/desk"


def cand(axis: str, mm: float, url: str = STORE, **extra) -> dict:
    return {"axis": axis, "value_mm": mm, "method": extra.pop("method", "json-ld"), "field": "", "evidence": "",
            "source_url": url, "chosen": extra.pop("chosen", True), **extra}


# --- the quote is in the source text -------------------------------------------------------------


@pytest.mark.parametrize(("unit", "canonical"), [
    ("cm", "cm"), ("см", "cm"), ("სმ", "cm"), ("centimetres", "cm"), ("CMT", "cm"),
    ("мм", "mm"), ("მმ", "mm"), ("m", "m"), ("метра", "m"), ('"', "in"), ("inches", "in"), ("ft", "ft"),
    ("kg", None),
])
def test_canonical_unit(unit, canonical):
    assert canonical_unit(unit) == canonical


def test_normalise_whitespace_case_punctuation_and_units():
    assert normalise("HEIGHT:\n  60см") == "height 60 cm"
    assert normalise("სიმაღლე: 170 სმ") == "სიმაღლე 170 cm"
    assert normalise("84,7 × 59,6 cm") == "84.7 x 59.6 cm"
    assert normalise("120х60 centimetres") == "120 x 60 cm"  # Cyrillic х
    assert normalise('16” W x 13" L') == "16 in w x 13 in l"
    assert normalise("Width · 76 cm\n- Length · 45 cm") == "width 76 cm length 45 cm"


@pytest.mark.parametrize(("quote", "text"), [
    ("Height: 60 cm", "Specs… HEIGHT:60см, weight 4 kg"),
    ("120 x 60 cm", "Table top 120×60 centimetres"),
    ("84.7 × 59.6 cm", "Size: 84,7 x 59,6 cm"),
    ("სიმაღლე: 170 სმ", "ზომები\nსიმაღლე:   170 სმ"),
    ("Высота 75 см", "Размеры: высота 75 сантиметров"),
])
def test_quote_found_despite_spelling(quote, text):
    assert quote_in_source(quote, text)


@pytest.mark.parametrize(("quote", "text"), [
    ("Height: 65 cm", "Height: 60 cm"),
    ("120 x 60 cm", "120 x 80 cm"),
    ("", "anything"),
    ("Height 60 cm", "Height 60 mm"),  # a different unit is a different statement
])
def test_quote_not_found(quote, text):
    assert not quote_in_source(quote, text)


def test_context_around_the_quote():
    text = "Box dimensions follow. " + "x " * 10 + "Height: 60 cm. Weight 4 kg"
    around = context_around("Height: 60 cm", text, chars=30)
    assert around is not None and "height 60 cm" in around and "box" not in around
    assert "box dimensions" in context_around("Height: 60 cm", text, chars=200)  # type: ignore[operator]
    assert context_around("Depth 9 cm", text) is None


# --- unit conversion ------------------------------------------------------------------------------


def test_numbers_in_reads_decimals_commas_thousands_and_fractions():
    assert numbers_in("84,7 × 59.6 cm") >= {84.7, 59.6}
    assert 1200 in numbers_in("1,200 mm") and 1234.5 in numbers_in("1,234.5 mm")
    assert 21.625 in numbers_in('Length 21 5/8 "')


def test_quote_units():
    assert quote_units("84.7 × 59.6 × 54.7 cm") == {"cm"}
    assert quote_units("Dimensions (cm): Height: 41.5") == {"cm"}
    assert quote_units('16” W x 13” L') == {"in"}
    assert quote_units('Width: 59.06" (150.0 cm)') == {"in", "cm"}
    assert quote_units('{"unitCode": "CMT", "value": 60}') >= {"cm"}
    assert quote_units("Height 75") == set()


@pytest.mark.parametrize(("value_mm", "quote", "unit", "expected"), [
    (1200, "Table top: 120 x 60 cm", None, "ok"),
    (600, '{"@type": "QuantitativeValue", "unitCode": "CMT", "value": 60}', None, "ok"),
    (457.2, '18"D x 30"W x 28"H', None, "ok"),
    (1092.2, '18"D x 30"W x 28"H', None, "mismatch"),        # 43 in isn't in the quote
    (549.275, 'Length21 5/8 "', None, "ok"),
    (1500, 'Width: 59.06" (150.0 cm)', None, "ok"),
    (415, "Dimensions (cm): Height: 41.5", None, "ok"),          # unit in the heading
    (41.5 * 25.4, "Dimensions (cm): Height: 41.5", None, "mismatch"),  # right number, wrong unit
    (750, "Height 75", None, "ok"),                               # no unit: any length unit
    (750, "Height 75", "cm", "ok"),
    (75, "Height 75", "cm", "mismatch"),                          # the stated unit counts
    (847, "84,7 × 59,6 × 54,7 cm", None, "ok"),
    (1080, "Height Range (cm) · Min 72 cm - Max 108 cm", None, "ok"),
])
def test_conversion(value_mm, quote, unit, expected):
    assert conversion(value_mm, quote, unit) == expected


def test_stated_in_allows_rounding_only():
    assert stated_in(751, {75.0}, ["cm"]) and not stated_in(790, {75.0}, ["cm"])


# --- packed-size words ------------------------------------------------------------------------------


@pytest.mark.parametrize("quote", [
    "Package dimensions: 65 x 45 x 175 cm",
    "Shipping size 70 x 50 cm",
    "Size unassembled: 85 x 138 x 11 cm",
    "შეფუთვის ზომა: 65x45 სმ",
    "ზომა ასაწყობი: 127 x 127 x 27 სმ",
    "Размеры в упаковке: 65x45x175 см",
    "Габариты коробки 70x50 см",
])
def test_packed_words_in_the_quote_decide_packed(quote):
    check = packed_check({"evidence": quote, "field": "page text"})
    assert check == PackedCheck("packed", check.word) and check.decided and check.warning


@pytest.mark.parametrize("quote", [
    "Size assembled: Width: 80 cm", "Размеры без упаковки: 60x42 см", "ზომა აწყობილი: 120 სმ", "Overall 16” W",
])
def test_assembled_words_or_none(quote):
    assert packed_check({"evidence": quote, "field": ""}).kind in ("assembled", "none")
    assert not packed_check({"evidence": quote, "field": ""}).warning


def test_the_parsers_packed_flag_decides():
    assert packed_check({"evidence": "65 x 45 cm", "packed": True}).kind == "packed"


def test_packed_words_in_the_label_count():
    assert packed_check({"evidence": "65 x 45 cm", "field": "description: შეფუთვა"}).kind == "packed"


def test_both_kinds_in_the_quote_go_to_the_judge():
    check = packed_check({"evidence": "Packed: 70 x 50 cm, assembled: 60 x 40 cm", "field": ""})
    assert check.kind == "unclear" and not check.decided


def test_packed_words_only_nearby_go_to_the_judge():
    check = packed_check({"evidence": "Height: 60 cm", "field": ""}, context="package contents height 60 cm")
    assert check.kind == "unclear" and not check.decided and check.warning
    assert packed_check({"evidence": "Height: 60 cm"}, context="assembled height 60 cm").kind == "assembled"
    assert packed_check({"evidence": "Height: 60 cm"}, context="product height 60 cm").kind == "none"


# --- conflicting and agreeing sources --------------------------------------------------------------


def test_agree_within_two_percent():
    assert agree(600, 611) and not agree(600, 615)


def test_source_sizes_compare_sides_by_length_not_by_name():
    sizes = source_sizes([cand("width", 600), cand("depth", 450), cand("height", 850),
                          cand("length", 450, "https://maker.test/x"), cand("width", 600, "https://maker.test/x")])
    assert [s.sides for s in sizes] == [(600, 450), (600, 450)]
    assert not conflicts([cand("width", 600), cand("depth", 450),
                          cand("length", 450, "https://maker.test/x"), cand("width", 600, "https://maker.test/x")])


def test_conflict_between_sources():
    found = conflicts([cand("height", 850), cand("height", 900, "https://maker.test/x")])
    assert len(found) == 1 and found[0].side == "height"
    assert found[0].describe() == "sources disagree on the height: 850 mm (shop.test) vs 900 mm (maker.test)"


def test_alternatives_on_one_page_are_not_conflicts():
    assert not conflicts([cand("height", 850), cand("height", 950, chosen=False)])


@pytest.mark.parametrize("flag", [{"rejected": "x"}, {"packed": True}, {"match": "uncertain"}])
def test_unusable_candidates_neither_conflict_nor_agree(flag):
    assert not conflicts([cand("height", 850), cand("height", 900, "https://maker.test/x", **flag)])
    dims = {"shape": "box", "height_mm": 850.0}
    assert not corroborated(dims, STORE, [cand("height", 850), cand("height", 850, "https://maker.test/x", **flag)])


def test_corroborated_needs_every_side_from_another_site():
    dims = {"shape": "box", "length_mm": 600.0, "width_mm": 450.0, "height_mm": 850.0}
    page = [cand("width", 600), cand("depth", 450), cand("height", 850)]
    other = "https://maker.test/w-100"
    full = [cand("length", 452, other), cand("width", 605, other), cand("height", 849, other)]
    assert corroborated(dims, STORE, page + full)
    assert not corroborated(dims, STORE, page + full[1:])  # one side not confirmed
    same_site = [{**c, "source_url": "https://shop.test/other-page"} for c in full]
    assert not corroborated(dims, STORE, page + same_site)  # the same site isn't independent
    off = [cand("length", 452, other), cand("width", 605, other), cand("height", 900, other)]
    assert not corroborated(dims, STORE, page + off)


# --- the same product identifier ------------------------------------------------------------------------


def test_identifiers_from_identity_and_name():
    assert identifiers({"brand": "Samsung", "sku": "157502"}, "Samsung RB34C7B4E22/WT BESPOKE - Black") == [
        "rb34c7b4e22wt", "rb34c7b4e22"]
    assert identifiers({"mpn": "801.042.68", "sku": "801.042.68"}, 'LACK Side table 21 5/8x21 5/8 "') == ["80104268"]
    assert identifiers({}, "Xiaomi Kingsmith Table ETD2 Dark Walnut") == ["etd2"]
    assert identifiers({"model": "287674008"}, "ქვაბი ARSHIA 287674008 2.6L Ø20") == ["287674008"]
    assert identifiers({"gtin": "8433840472089"}, "Table 120x60cm") == ["8433840472089"]
    assert identifiers({"sku": "50703"}, "Oak table") == []  # the store's SKU is internal


def test_norm_id():
    assert norm_id("RB34C7B4E22/WT") == "rb34c7b4e22wt" and norm_id("801.042.68") == "80104268"


def test_identifier_check():
    ids = ["rb34c7b4e22"]
    assert identifier_check(ids, "https://samsung.com/uk/rb34c7b4e22-wt/", "", None) == "match"  # in the URL
    assert identifier_check(ids, "https://x.test/p", "Model RB34C7B4E22 height 185 cm", None) == "match"
    assert identifier_check(ids, "https://x.test/p", "185 cm", "Spec sheet for RB 34C7 B4E22") == "match"
    assert identifier_check(ids, "https://x.test/p", "185 cm", "Spec sheet for RB34C7B5E22") == "missing"
    assert identifier_check(ids, "https://x.test/p", "185 cm", None) == "unknown"  # no text: judge
    assert identifier_check([], "https://x.test/p", "185 cm", "anything") == "unknown"  # nothing to compare


def test_is_external():
    assert is_external({"method": "research", "source_url": "https://maker.test/x"}, STORE)
    assert not is_external({"method": "research", "source_url": "https://www.shop.test/other"}, STORE)
    assert not is_external({"method": "json-ld", "source_url": "https://maker.test/x"}, STORE)


# --- category norms ----------------------------------------------------------------------------------

POOL = CategoryNorm("inflatable_pool", "inflatable pool", "cylinder", {"diameter": 1500, "height": 300},
                    {"diameter": 6000, "height": 1300}, {"height/diameter": [0.1, 0.6]})


def test_no_norms_means_not_checked():
    assert norms_check({"shape": "box", "height_mm": 1.0}, None) is None


def test_within_norms():
    assert norms_check({"shape": "cylinder", "diameter_mm": 3050.0, "height_mm": 760.0}, POOL) == []


def test_outside_norms():
    problems = norms_check({"shape": "cylinder", "diameter_mm": 305.0, "height_mm": 760.0}, POOL)
    assert problems is not None and len(problems) == 2
    assert problems[0] == "diameter 305 mm is below the usual 1500 mm for an inflatable pool"
    assert problems[1].startswith("height/diameter ratio 2.49 is outside 0.1–0.6")


def test_norms_shape_and_sides_by_length():
    desk = CategoryNorm("desk", "desk", "box", {"length": 600, "width": 400}, {"length": 2400, "width": 1000}, {})
    assert norms_check({"shape": "box", "length_mm": 500.0, "width_mm": 1200.0, "height_mm": 750.0}, desk) == []
    assert norms_check({"shape": "cylinder", "diameter_mm": 900.0}, desk) == ["a desk is usually a box, not a cylinder"]


def test_numbers_with_space_thousands_separators():
    assert 1853 in numbers_in("Height 1 853") and 1853 in numbers_in("Height 1 853 mm")
    assert {28.0, 450.0, 28450.0} <= numbers_in("28 450")  # ambiguous: both readings
    assert conversion(1853, "Height 1 853\n\nWidth 595 Overall dimensions (millimetre)") == "ok"
