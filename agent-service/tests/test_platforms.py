"""Shopify and WooCommerce fast paths: detection, embedded JSON and API payload parsing."""

import json

from app.tools.platforms import (
    PlatformPage,
    detect_platform,
    embedded_shopify_product,
    parse_shopify,
    parse_woocommerce,
    platform_product,
)

SHOPIFY_URL = "https://shop.ge/collections/tables/products/oak-desk?variant=222"
WOO_URL = "https://wp.ge/product/oak-desk/"

SHOPIFY_JSON = {
    "product": {
        "id": 1,
        "title": "Oak desk",
        "handle": "oak-desk",
        "vendor": "Oakline",
        "body_html": "<p>Solid oak.</p><ul><li>Height: 75 cm</li><li>Dimensions: 120 x 60 x 75 cm</li></ul>",
        "options": [{"name": "Size", "position": 1, "values": ["120 x 60 cm", "160 x 80 cm"]}],
        "variants": [
            {"id": 111, "title": "120 x 60 cm", "option1": "120 x 60 cm", "sku": "DSK-120", "barcode": "4006381333931"},
            {"id": 222, "title": "160 x 80 cm", "option1": "160 x 80 cm", "sku": "DSK-160", "barcode": ""},
        ],
        "images": [{"src": "https://cdn.shopify.com/a.jpg"}, {"src": "//cdn.shopify.com/b.jpg"}],
    }
}

WOO_JSON = [
    {
        "id": 7,
        "name": "Oak desk &amp; drawer",
        "slug": "oak-desk",
        "sku": "WD-1",
        "short_description": "<p>Short.</p>",
        "description": "<p>Width: 120 cm</p><p>Depth: 60 cm</p>",
        "brands": [{"id": 1, "name": "Oakline"}],
        "attributes": [
            {"id": 1, "name": "Height", "terms": [{"id": 3, "name": "75 cm"}]},
            {"id": 2, "name": "Colour", "terms": [{"id": 4, "name": "Oak"}, {"id": 5, "name": "Walnut"}]},
        ],
        "variations": [{"id": 8, "attributes": [{"name": "Colour", "value": "oak"}]}],
        "images": [{"id": 9, "src": "https://wp.ge/img/desk.jpg"}],
    }
]


def axes(product):
    return {d.axis: d.value_mm for d in product.dimensions}


# --- detection --------------------------------------------------------------------------


def test_detect_shopify():
    page = detect_platform('<script src="https://cdn.shopify.com/s/x.js"></script>', SHOPIFY_URL)
    assert page == PlatformPage("shopify", "oak-desk", "https://shop.ge/products/oak-desk.json")


def test_detect_shopify_keeps_an_encoded_handle():
    url = "https://isurve.ge/products/%E1%83%94%E1%83%9B-arshia"
    page = detect_platform("window.Shopify = {}", url)
    assert page is not None and page.api_url == "https://isurve.ge/products/%E1%83%94%E1%83%9B-arshia.json"


def test_detect_woocommerce():
    html = '<link rel="stylesheet" href="/wp-content/plugins/woocommerce/style.css">'
    assert detect_platform(html, WOO_URL) == PlatformPage(
        "woocommerce", "oak-desk", "https://wp.ge/wp-json/wc/store/v1/products?slug=oak-desk"
    )
    assert detect_platform(html, "https://wp.ge/?product=oak-desk").handle == "oak-desk"  # type: ignore[union-attr]


def test_no_platform():
    assert detect_platform("<html>plain</html>", "https://shop.ge/products/x") is None
    assert detect_platform("cdn.shopify.com", "https://shop.ge/collections/all") is None  # not a product page


# --- Shopify ----------------------------------------------------------------------------


def test_shopify_json_payload():
    product = parse_shopify(SHOPIFY_JSON, SHOPIFY_URL)
    assert product is not None
    assert (product.name, product.brand) == ("Oak desk", "Oakline")
    assert product.selected_variant is not None and product.selected_variant.id == "222"  # ?variant=222
    assert product.sku == "DSK-160" and product.gtin is None
    assert axes(product) == {"height": 750.0}  # the "Height:" line; the combined line is left for regex
    assert product.dimensions[0].syntax == "shopify"
    assert product.dimension_texts[0] == "Size: 160 x 80 cm"  # the selected variant's options first
    assert "Dimensions: 120 x 60 x 75 cm" in product.dimension_texts[1]
    assert product.images == ["https://cdn.shopify.com/a.jpg", "https://cdn.shopify.com/b.jpg"]
    assert product.identity() == {"brand": "Oakline", "sku": "DSK-160"}


def test_shopify_first_variant_without_a_variant_in_the_url():
    product = parse_shopify(SHOPIFY_JSON, "https://shop.ge/products/oak-desk")
    assert product is not None and product.sku == "DSK-120" and product.gtin == "4006381333931"


def test_shopify_js_format_and_default_title():
    js = {
        "title": "Pot", "handle": "pot", "vendor": "isurve", "description": "<p>დიამეტრი: 20 სმ</p>",
        "options": ["Title"], "variants": [{"id": 5, "title": "Default Title", "options": ["Default Title"], "sku": "P1"}],
    }
    product = parse_shopify(js, "https://isurve.ge/products/pot")
    assert product is not None
    assert product.brand is None  # the vendor is the store itself
    assert axes(product) == {"diameter": 200.0}
    assert "Default Title" not in "\n".join(product.dimension_texts)


def test_shopify_rejects_other_json():
    assert parse_shopify({"errors": "Not Found"}, SHOPIFY_URL) is None
    assert parse_shopify([1, 2], SHOPIFY_URL) is None


def test_embedded_shopify_product():
    product = {"id": 1, "handle": "oak-desk", "title": "Oak desk", "variants": [{"id": 1}]}
    html = (
        '<script type="application/json" id="cart">{"items": []}</script>'
        '<script type="application/json" data-product-json>' + json.dumps({"product": product}) + "</script>"
    )
    assert embedded_shopify_product(html, "oak-desk") == product
    assert embedded_shopify_product(html, "other") is None
    assert embedded_shopify_product('<script type="application/json">{broken</script>', "oak-desk") is None


# --- WooCommerce ------------------------------------------------------------------------


def test_woocommerce_store_api_payload():
    product = parse_woocommerce(WOO_JSON, WOO_URL, "oak-desk")
    assert product is not None
    assert (product.name, product.brand, product.sku) == ("Oak desk & drawer", "Oakline", "WD-1")
    assert axes(product) == {"height": 750.0, "width": 1200.0, "depth": 600.0}
    assert {d.syntax for d in product.dimensions} == {"woocommerce"}
    assert product.attributes == ["Height: 75 cm", "Colour: Oak, Walnut"]
    assert product.variants[0].options == {"Colour": "oak"}
    assert product.images == ["https://wp.ge/img/desk.jpg"]


def test_woocommerce_dimensions_field_needs_a_unit():
    item = {**WOO_JSON[0], "description": "", "attributes": [], "dimensions": {"length": "120 cm", "width": "60", "height": ""}}
    product = parse_woocommerce([item], WOO_URL, "oak-desk")
    assert product is not None
    assert axes(product) == {"length": 1200.0}
    assert "width: 60 (no unit)" in product.dimension_texts


def test_woocommerce_picks_the_slug_or_gives_up():
    other = {**WOO_JSON[0], "slug": "other", "name": "Other"}
    assert parse_woocommerce([other, WOO_JSON[0]], WOO_URL, "oak-desk").name == "Oak desk & drawer"  # type: ignore[union-attr]
    assert parse_woocommerce([other, {**other, "slug": "third"}], WOO_URL, "oak-desk") is None
    assert parse_woocommerce([], WOO_URL, "oak-desk") is None


def test_platform_product_dispatches():
    shop = PlatformPage("shopify", "oak-desk", "https://shop.ge/products/oak-desk.json")
    woo = PlatformPage("woocommerce", "oak-desk", "https://wp.ge/wp-json/wc/store/v1/products?slug=oak-desk")
    assert platform_product(shop, SHOPIFY_JSON, SHOPIFY_URL).platform == "shopify"  # type: ignore[union-attr]
    assert platform_product(woo, WOO_JSON, WOO_URL).platform == "woocommerce"  # type: ignore[union-attr]
