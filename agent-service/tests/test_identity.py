import pytest

from app.tools.identity import merge_identity, text_identity


@pytest.mark.parametrize("text, identity", [
    ("Brand: Acme\nModel: DSK-120\nSKU: 12345", {"brand": "Acme", "model": "DSK-120", "sku": "12345"}),
    ("ბრენდი: ARSHIA მოდელი: 287674008 კოდი: 26568", {"brand": "ARSHIA", "model": "287674008", "sku": "26568"}),
    ("მწარმოებელი: MIDEA მოდელი: MERD86FGG01", {"brand": "MIDEA", "model": "MERD86FGG01"}),
    ("Бренд: Intex\nМодель: 28273\nАртикул: INT-28273", {"brand": "Intex", "model": "28273", "sku": "INT-28273"}),
    ("Производитель: Bestway | Код товара: 556677", {"brand": "Bestway", "sku": "556677"}),
    ("EAN: 4006381333931", {"gtin": "4006381333931"}),
    ("Штрихкод: 4006381333931", {"gtin": "4006381333931"}),
    ("შტრიხკოდი: 4006381333931", {"gtin": "4006381333931"}),
    ("Barcode: 4006381333932", {}),  # wrong check digit
    ("Brand: Acme Model number: X-100", {"brand": "Acme", "model": "X-100"}),
    ("Model No.: MERD86FGG01 კლასი A+", {"model": "MERD86FGG01"}),
    ("Manufacturer part number: 28273-NP", {"mpn": "28273-NP"}),
])
def test_text_identity(text, identity):
    assert text_identity(text) == identity


def test_country_of_manufacture_is_not_a_brand():
    assert text_identity("მწარმოებელი ქვეყანა: ჩინეთი") == {}
    assert text_identity("Страна производитель: Китай") == {}


def test_warranty_note_is_not_a_brand():
    assert text_identity("Brand: გარანტია 5 წელი") == {}


def test_first_value_wins_and_prose_lines_are_skipped():
    assert text_identity("Brand: Acme\nBrand: Other") == {"brand": "Acme"}
    assert text_identity("x" * 400 + " Brand: Acme") == {}


def test_merge_identity_keeps_the_first_source_per_field():
    merged = merge_identity({"brand": "Acme", "sku": None}, {"brand": "Other", "sku": "1", "gtin": "4006381333931"}, {})
    assert merged == {"brand": "Acme", "sku": "1", "gtin": "4006381333931"}
    assert list(merge_identity({"sku": "1"}, {"brand": "A"})) == ["brand", "sku"]  # fixed key order
