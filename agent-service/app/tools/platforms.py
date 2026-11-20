"""Platform fast paths (plan section 3.2): Shopify and WooCommerce product data.

`detect_platform` recognises the store from the page and builds the API URL:
- Shopify: /products/<handle>.json. Many themes already embed the same product
  JSON in the page (`embedded_shopify_product`), which saves a request; that
  matters for stores like isurve.ge that block after one request.
- WooCommerce: the Store API, /wp-json/wc/store/v1/products?slug=<slug>.

The caller fetches the API URL through the graph context (safe_fetch, so the
SSRF guard applies) and hands the JSON to `platform_product`. Neither API has
a standard dimensions field everywhere (Shopify keeps them in metafields;
WooCommerce added `dimensions` to the Store API only recently, without a unit),
so dimensions come from "label: value" lines in options, attributes and the
description, and the rest of that text goes to the regex parser.
"""

import html as html_lib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from app.tools.dimensions import parse_length
from app.tools.jsonld import Dimension, Method, clean_brand, clean_code, clean_gtin, description_dimensions
from app.tools.page_text import html_fragment_text
from app.tools.urls import domain_of

Platform = Literal["shopify", "woocommerce"]

SHOPIFY_MARKERS = ("cdn.shopify.com", "Shopify.shop", "window.Shopify", "shopify-section", ".myshopify.com")
WOOCOMMERCE_MARKERS = ("wp-content/plugins/woocommerce", "woocommerce-product", "wc-block-", "single-product")
WOOCOMMERCE_AXES = ("length", "width", "height")
DEFAULT_VARIANT_TITLES = frozenset({"default title", "default"})

_SHOPIFY_HANDLE = re.compile(r"/products/([^/?#]+)")
_JSON_SCRIPT = re.compile(r"<script\b[^>]*type=[\"']application/json[\"'][^>]*>(.*?)</script>", re.S | re.I)


@dataclass(frozen=True)
class PlatformPage:
    platform: Platform
    handle: str  # Shopify handle or WooCommerce slug, as it appears in the URL
    api_url: str


@dataclass(frozen=True)
class Variant:
    id: str | None
    title: str | None
    sku: str | None
    gtin: str | None
    options: dict[str, str]  # option name → value, e.g. {"Size": "120x60 cm"}


@dataclass
class PlatformProduct:
    platform: Platform
    name: str | None = None
    brand: str | None = None
    sku: str | None = None
    gtin: str | None = None
    description: str = ""  # plain text
    attributes: list[str] = field(default_factory=list)  # "Width: 120 cm" lines
    variants: list[Variant] = field(default_factory=list)
    selected_variant: Variant | None = None
    images: list[str] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)
    dimension_texts: list[str] = field(default_factory=list)  # for the regex parser, most specific first

    def identity(self) -> dict[str, str]:
        keys = ("brand", "sku", "gtin")
        return {k: v for k in keys if (v := getattr(self, k))}


# --- detection -------------------------------------------------------------------


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _woocommerce_slug(url: str) -> str | None:
    parts = urlsplit(url)
    if slug := parse_qs(parts.query).get("product", [None])[0]:
        return slug
    segments = [s for s in parts.path.split("/") if s]
    return segments[-1] if segments else None


def detect_platform(page_html: str, url: str) -> PlatformPage | None:
    """Shopify or WooCommerce product page, with the URL of its product API; None otherwise."""
    if any(marker in page_html for marker in SHOPIFY_MARKERS):
        if match := _SHOPIFY_HANDLE.search(urlsplit(url).path):
            handle = match.group(1).removesuffix(".json").removesuffix(".js")
            return PlatformPage("shopify", handle, f"{_origin(url)}/products/{handle}.json")
    if any(marker in page_html for marker in WOOCOMMERCE_MARKERS) and (slug := _woocommerce_slug(url)):
        return PlatformPage("woocommerce", slug, f"{_origin(url)}/wp-json/wc/store/v1/products?slug={slug}")
    return None


# --- small helpers -----------------------------------------------------------------


def _walk(obj: Any) -> Iterator[dict[str, Any]]:
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk(item)


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    text = html_lib.unescape(str(value)).strip()
    return text or None


def _image_urls(values: Any, base_url: str) -> list[str]:
    urls = []
    for item in values if isinstance(values, list) else []:
        src = item.get("src") if isinstance(item, dict) else item
        if text := _text(src):
            urls.append(urljoin(base_url, text))
    return list(dict.fromkeys(urls))


def _not_the_store(brand: str | None, page_url: str) -> str | None:
    """Shopify's vendor is often the shop itself ("isurve"): that is no brand."""
    if not brand:
        return None
    squashed = re.sub(r"[\s.\-]", "", brand.lower())
    return None if squashed and squashed in re.sub(r"[.\-]", "", domain_of(page_url)) else brand


def _option_lines(variant: Variant | None) -> list[str]:
    if variant is None:
        return []
    return [f"{name}: {value}" for name, value in variant.options.items() if value.lower() not in DEFAULT_VARIANT_TITLES]


def _fill_dimensions(product: PlatformProduct, method: Method, *texts: str) -> None:
    for text in texts:
        if not text:
            continue
        found, _ = description_dimensions(text, method)
        product.dimensions += [d for d in found if (d.axis, d.value_mm) not in {(x.axis, x.value_mm) for x in product.dimensions}]
        product.dimension_texts.append(text)


# --- Shopify ---------------------------------------------------------------------------


def embedded_shopify_product(page_html: str, handle: str) -> dict[str, Any] | None:
    """The product JSON a Shopify theme put in the page (<script type="application/json">), if any."""
    wanted = unquote(handle).lower()
    for match in _JSON_SCRIPT.finditer(page_html):
        try:
            data = json.loads(match.group(1))
        except ValueError:
            continue
        for node in _walk(data):
            if isinstance(node.get("variants"), list) and unquote(str(node.get("handle", ""))).lower() == wanted:
                return node
    return None


def _shopify_option_names(product: dict[str, Any]) -> list[str]:
    names = []
    for option in product.get("options") or []:
        name = option.get("name") if isinstance(option, dict) else option
        names.append(_text(name) or f"Option {len(names) + 1}")
    return names


def _shopify_variant(raw: dict[str, Any], option_names: list[str]) -> Variant:
    values = raw.get("options") if isinstance(raw.get("options"), list) else [
        raw.get(f"option{i}") for i in (1, 2, 3)
    ]
    options = {
        (option_names[i] if i < len(option_names) else f"Option {i + 1}"): text
        for i, value in enumerate(values)
        if (text := _text(value))
    }
    return Variant(
        id=_text(raw.get("id")),
        title=_text(raw.get("title")),
        sku=clean_code(raw.get("sku")),
        gtin=clean_gtin(raw.get("barcode")),
        options=options,
    )


def _selected(variants: list[Variant], page_url: str) -> Variant | None:
    wanted = parse_qs(urlsplit(page_url).query).get("variant", [None])[0]
    chosen = next((v for v in variants if wanted and v.id == wanted), None)
    return chosen or (variants[0] if variants else None)


def parse_shopify(data: Any, page_url: str) -> PlatformProduct | None:
    """/products/<handle>.json ({"product": {...}}), the .js format, or an embedded product."""
    raw = data.get("product", data) if isinstance(data, dict) else None
    if not isinstance(raw, dict) or not (raw.get("title") or raw.get("variants")):
        return None
    option_names = _shopify_option_names(raw)
    variants = [_shopify_variant(v, option_names) for v in raw.get("variants") or [] if isinstance(v, dict)]
    selected = _selected(variants, page_url)
    product = PlatformProduct(
        platform="shopify",
        name=_text(raw.get("title")),
        brand=_not_the_store(clean_brand(raw.get("vendor")), page_url),
        sku=selected.sku if selected else None,
        gtin=selected.gtin if selected else None,
        description=html_fragment_text(_text(raw.get("body_html") or raw.get("description")) or ""),
        variants=variants,
        selected_variant=selected,
        images=_image_urls(raw.get("images"), page_url),
    )
    _fill_dimensions(product, "shopify", "\n".join(_option_lines(selected)), product.description)
    return product


# --- WooCommerce ---------------------------------------------------------------------


def _woocommerce_attributes(raw: dict[str, Any]) -> list[str]:
    lines = []
    for attribute in raw.get("attributes") or []:
        if not isinstance(attribute, dict) or not (name := _text(attribute.get("name"))):
            continue
        terms = [t for term in attribute.get("terms") or [] if isinstance(term, dict) and (t := _text(term.get("name")))]
        if terms:
            lines.append(f"{name}: {', '.join(terms)}")
    return lines


def _woocommerce_dimensions(raw: dict[str, Any]) -> tuple[list[Dimension], list[str]]:
    """The Store API's `dimensions` object: used only when a value carries its unit ("120 cm")."""
    dims = raw.get("dimensions")
    found, texts = [], []
    for axis in WOOCOMMERCE_AXES if isinstance(dims, dict) else ():
        value = _text(dims.get(axis))
        if not value:
            continue
        if mm := parse_length(value):
            found.append(Dimension(axis, mm, "woocommerce", f"dimensions.{axis}", value))  # type: ignore[arg-type]
        else:
            texts.append(f"{axis}: {value} (no unit)")
    return found, texts


def _woocommerce_variant(raw: dict[str, Any]) -> Variant:
    options = {
        name: value
        for attribute in raw.get("attributes") or []
        if isinstance(attribute, dict) and (name := _text(attribute.get("name"))) and (value := _text(attribute.get("value")))
    }
    return Variant(id=_text(raw.get("id")), title=None, sku=None, gtin=None, options=options)


def _brand_names(raw: dict[str, Any]) -> str | None:
    brands = raw.get("brands") or []
    names = [b.get("name") for b in brands if isinstance(b, dict)]
    return next((brand for name in names if (brand := clean_brand(name))), None)


def parse_woocommerce(data: Any, page_url: str, slug: str) -> PlatformProduct | None:
    """The Store API's product list for ?slug=...: the product with that slug (or the only one)."""
    items = [i for i in (data if isinstance(data, list) else [data]) if isinstance(i, dict) and i.get("name")]
    raw = next((i for i in items if unquote(str(i.get("slug", ""))) == unquote(slug)), items[0] if len(items) == 1 else None)
    if raw is None:
        return None
    description = "\n".join(
        text for key in ("short_description", "description") if (text := html_fragment_text(_text(raw.get(key)) or ""))
    )
    product = PlatformProduct(
        platform="woocommerce",
        name=_text(raw.get("name")),
        brand=_brand_names(raw),
        sku=clean_code(raw.get("sku")),
        description=description,
        attributes=_woocommerce_attributes(raw),
        variants=[_woocommerce_variant(v) for v in raw.get("variations") or [] if isinstance(v, dict)],
        images=_image_urls(raw.get("images"), page_url),
    )
    product.dimensions, unitless = _woocommerce_dimensions(raw)
    _fill_dimensions(product, "woocommerce", "\n".join(product.attributes), description)
    product.dimension_texts += unitless
    return product


def platform_product(page: PlatformPage, payload: Any, page_url: str) -> PlatformProduct | None:
    if page.platform == "shopify":
        return parse_shopify(payload, page_url)
    return parse_woocommerce(payload, page_url, page.handle)
