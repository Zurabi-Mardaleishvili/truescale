"""Structured-data extraction on small inline pages (real store fixtures: test_fixtures.py)."""

import json

import pytest

from app.tools.jsonld import description_identity, extract_product, gtin_is_valid

BASE = "https://shop.ge/p/desk-120"


def page(*json_ld: dict, head: str = "", body: str = "") -> str:
    scripts = "".join(f'<script type="application/ld+json">{json.dumps(d, ensure_ascii=False)}</script>' for d in json_ld)
    return f"<html><head>{head}{scripts}</head><body>{body}</body></html>"


def dims(product) -> dict[str, float]:
    return {d.axis: d.value_mm for d in product.dimensions}


def test_json_ld_product_with_quantitative_values():
    p = extract_product(page({
        "@context": "https://schema.org", "@type": "Product", "name": "Desk 120",
        "brand": {"@type": "Brand", "name": "Oakline"}, "mpn": "DSK-120", "gtin13": "4006381333931",
        "sku": "12345", "image": ["/img/1.jpg", {"@type": "ImageObject", "url": "https://cdn.ge/2.jpg"}],
        "width": {"@type": "QuantitativeValue", "value": 120, "unitCode": "CMT"},
        "depth": {"@type": "QuantitativeValue", "value": "60", "unitText": "cm"},
        "height": "75 cm",
    }), BASE)
    assert (p.name, p.brand, p.mpn, p.gtin, p.sku) == ("Desk 120", "Oakline", "DSK-120", "4006381333931", "12345")
    assert p.images == ["https://shop.ge/img/1.jpg", "https://cdn.ge/2.jpg"]
    assert dims(p) == {"width": 1200, "depth": 600, "height": 750}
    assert p.identity() == {"brand": "Oakline", "mpn": "DSK-120", "gtin": "4006381333931", "sku": "12345"}
    assert p.syntaxes == ["json-ld"]


def test_graph_and_additional_property_in_russian_and_georgian():
    p = extract_product(page({"@context": "https://schema.org", "@graph": [
        {"@type": "WebPage", "name": "Page"},
        {"@type": "Product", "name": "Бассейн", "model": {"@type": "ProductModel", "name": "28273"},
         "additionalProperty": [
             {"@type": "PropertyValue", "name": "Диаметр, см", "value": "305"},
             {"@type": "PropertyValue", "name": "სიმაღლე", "value": "76 სმ"},
             {"@type": "PropertyValue", "name": "Размер упаковки", "value": "60 x 40 x 30 см"},
             {"@type": "PropertyValue", "name": "Цвет", "value": "синий"},
         ]},
    ]}), BASE)
    assert p.name == "Бассейн"
    assert p.model == "28273"
    assert dims(p) == {"diameter": 3050, "height": 760}
    assert p.dimension_texts == ["Размер упаковки: 60 x 40 x 30 см"]
    evidence = {d.axis: (d.field, d.raw) for d in p.dimensions}
    assert evidence["diameter"] == ("additionalProperty: Диаметр, см", "305")


def test_labelled_lines_in_description():
    # The isurve.ge (Shopify) pattern: dimensions only as lines in the description.
    description = (
        "პროდუქტის აღწერა:\n\nმასალა: ლამინატი\nსიმაღლე: 170 სმ\n\nსიგანე: 60 სმ\n"
        "სიღრმე: 42.5 სმ\nშეფუთვის სიმაღლე: 30 სმ\nზომა: 170 x 60 x 42.5 სმ\nფერი: თეთრი"
    )
    p = extract_product(page({"@type": "Product", "name": "Wardrobe", "description": description}), BASE)
    assert dims(p) == {"height": 1700, "width": 600, "depth": 425}
    evidence = {d.axis: (d.field, d.raw) for d in p.dimensions}
    assert evidence["height"] == ("description: სიმაღლე", "სიმაღლე: 170 სმ")
    # The package height is never taken as the product's height.
    assert p.dimension_texts == ["შეფუთვის სიმაღლე: 30 სმ", "ზომა: 170 x 60 x 42.5 სმ"]


def test_html_description_and_unit_in_label():
    description = "<ul><li>Ширина, см: 120</li><li>Высота (cm): 75</li><li>Width/Height: 80</li></ul>"
    p = extract_product(page({"@type": "Product", "name": "Стол", "description": description}), BASE)
    assert dims(p) == {"width": 1200, "height": 750}
    assert p.dimension_texts == ["Width/Height: 80"]


def test_structured_fields_and_description_agree_without_duplicates():
    p = extract_product(page({"@type": "Product", "name": "X", "description": "Width: 120 cm",
                              "width": {"value": 120, "unitCode": "CMT"}}), BASE)
    assert [(d.axis, d.field) for d in p.dimensions] == [("width", "width")]


def test_packaging_additional_property_is_skipped():
    p = extract_product(page({"@type": "Product", "name": "X", "additionalProperty": [
        {"@type": "PropertyValue", "name": "Package width", "value": "30 cm"}]}), BASE)
    assert p.dimensions == []
    assert p.dimension_texts == ["Package width: 30 cm"]


def test_junk_identifiers_are_dropped():
    # isurve.ge puts an instalment label in sku/mpn; Shopify's productID is internal.
    p = extract_product(page({"@type": "Product", "name": "X", "sku": "/ თვეში 21 ლარი",
                              "mpn": "/ თვეში 21 ლარი", "productID": 6869111865414,
                              "gtin13": "4006381333932", "gtin": None}), BASE)
    assert (p.sku, p.mpn, p.gtin) == (None, None, None)


@pytest.mark.parametrize("gtin, valid", [
    ("4006381333931", True), ("4006381333932", False), ("96385074", True),
    ("036000291452", True), ("10614141000415", True), ("12345", False), ("40063813339a1", False),
])
def test_gtin_check_digit(gtin, valid):
    assert gtin_is_valid(gtin) is valid


def test_gtin_with_spaces_is_normalised():
    p = extract_product(page({"@type": "Product", "name": "X", "gtin13": "400 6381 333931"}), BASE)
    assert p.gtin == "4006381333931"


@pytest.mark.parametrize("description, identity", [
    ("ფერი: მწვანე\nბრენდი: ARSHIA მოდელი: 287674008 კოდი: 26568", {"brand": "ARSHIA", "model": "287674008"}),
    ("<p>მწარმოებელი:  MIDEA  მოდელი: MERD86FGG01</p>", {"brand": "MIDEA", "model": "MERD86FGG01"}),
    ("Производитель: Bosch\nМодель: KGN39VLEB", {"brand": "Bosch", "model": "KGN39VLEB"}),
    ("მწარმოებელი ქვეყანა: ჩინეთი", {}),  # country of manufacture, not a brand
    ("ბრენდი: გარანტია 2 წელი", {}),  # a warranty note
    ("Model year: 2024", {}),
])
def test_description_identity(description, identity):
    assert description_identity(description) == identity


def test_warranty_brand_is_replaced_from_description():
    # The isurve.ge pattern: JSON-LD brand is a warranty note, the real one is in the text.
    p = extract_product(page({
        "@type": "Product", "name": "მინი მაცივარი MIDEA MERD86FGG01",
        "brand": {"@type": "Brand", "name": "გარანტია 2 წელი"},
        "description": "ფერი: თეთრი\nმწარმოებელი:  MIDEA  მოდელი: MERD86FGG01",
    }), BASE)
    assert (p.brand, p.model) == ("MIDEA", "MERD86FGG01")


def test_structured_brand_wins_over_description():
    p = extract_product(page({"@type": "Product", "name": "X", "brand": "Midea",
                              "description": "ბრენდი: Other"}), BASE)
    assert p.brand == "Midea"


@pytest.mark.parametrize("brand", ["გარანტია 5 წელი", "ხარისხის გარანტია", "2 year warranty", "Гарантия 1 год"])
def test_warranty_notes_are_not_brands(brand):
    p = extract_product(page({"@type": "Product", "name": "X", "brand": brand}), BASE)
    assert p.brand is None


def test_value_without_unit_is_not_guessed():
    p = extract_product(page({"@type": "Product", "name": "X", "width": 120}), BASE)
    assert p.dimensions == []
    assert p.dimension_texts == ["width: 120"]


def test_main_product_wins_over_related_products():
    main = {"@type": "Product", "name": "Desk", "sku": "1", "image": "/a.jpg",
            "width": {"value": 120, "unitCode": "CMT"}}
    related = {"@type": "Product", "name": "Chair", "width": {"value": 45, "unitCode": "CMT"}}
    p = extract_product(page(related, main), BASE)
    assert p.name == "Desk"
    assert dims(p) == {"width": 1200}


def test_microdata_and_open_graph_fill_gaps():
    head = ('<meta property="og:title" content="OG title">'
            '<meta property="og:image" content="/og.jpg">'
            '<meta property="product:brand" content="Intex">')
    body = ('<div itemscope itemtype="https://schema.org/Product"><span itemprop="name">Pool</span>'
            '<div itemprop="height" itemscope itemtype="https://schema.org/QuantitativeValue">'
            '<meta itemprop="value" content="76"><meta itemprop="unitCode" content="CMT"></div></div>')
    p = extract_product(page(head=head, body=body), BASE)
    assert p.name == "Pool"  # microdata beats og:title
    assert p.brand == "Intex"  # only in Open Graph
    assert p.images == ["https://shop.ge/og.jpg"]
    assert dims(p) == {"height": 760}
    assert p.syntaxes == ["microdata", "opengraph"]


def test_broken_json_ld_does_not_crash():
    html = '<script type="application/ld+json">{"@type": "Product", "name": </script>' \
           '<meta property="og:title" content="Still here">'
    assert extract_product(html, BASE).name == "Still here"


def test_page_without_structured_data():
    p = extract_product("<html><body><h1>Nothing</h1></body></html>", BASE)
    assert p.name is None and p.dimensions == [] and p.syntaxes == []
