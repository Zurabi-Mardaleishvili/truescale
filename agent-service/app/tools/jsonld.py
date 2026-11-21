"""Product data from JSON-LD, microdata and Open Graph (plan section 3.2).

Deterministic: no LLM. Picks the main Product node (JSON-LD first, then
microdata), fills gaps from the other syntaxes, and turns every dimension
it can read into millimetres, keeping the raw value as evidence. Sources:
the width/height/depth/length/diameter fields, additionalProperty, and
"label: value" lines in the Product's description ("სიმაღლე: 170 სმ").
Packaging labels are skipped. Combined strings like "120 x 60 x 75 cm" are
left for the regex parser (they're collected in `dimension_texts`).
"""

import html
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urljoin

import extruct

from app.tools.dimensions import normalize_unit, parse_length, unit_in_label

Axis = Literal["width", "height", "depth", "length", "diameter"]
Syntax = Literal["json-ld", "microdata", "opengraph"]
# Where a dimension came from (plan 3.5 sets a base confidence per method).
Method = Literal["shopify", "woocommerce", "json-ld", "microdata", "opengraph", "regex", "llm"]

PRODUCT_TYPES = frozenset({"Product", "ProductModel", "IndividualProduct", "SomeProducts", "ProductGroup"})
DIMENSION_KEYS: tuple[Axis, ...] = ("width", "height", "depth", "length", "diameter")
GTIN_KEYS = ("gtin", "gtin13", "gtin12", "gtin14", "gtin8")

# Labels in additionalProperty names and description lines, lowercased (English, Russian, Georgian).
AXIS_WORDS: dict[Axis, tuple[str, ...]] = {
    "width": ("width", "ширина", "სიგანე"),
    "height": ("height", "высота", "სიმაღლე"),
    "depth": ("depth", "глубина", "სიღრმე"),
    "length": ("length", "длина", "სიგრძე"),
    "diameter": ("diameter", "диаметр", "დიამეტრი"),
}
DIMENSIONS_WORDS = ("dimension", "size", "габарит", "размер", "ზომა", "განზომილ")
# A label with one of these describes the box it ships in, not the product.
PACKAGING_WORDS = ("package", "packaging", "packing", "shipping", "box", "упаков", "коробк", "შეფუთ")

# "label: value" identity lines in descriptions; several can share one line
# ("ბრენდი: ARSHIA მოდელი: 287674008 კოდი: 26568"). A label only counts when a
# colon follows it directly, so "მწარმოებელი ქვეყანა:" (country) is not a brand.
BRAND_LABELS = ("ბრენდი", "მწარმოებელი", "brand", "manufacturer", "бренд", "производитель")
MODEL_LABELS = ("მოდელი", "model", "модель")
_ANY_LABEL = re.compile(r"(?<![\w-])([^\s:]{2,20})\s*:\s*")
# A "brand" containing one of these is a warranty note (isurve.ge: "გარანტია 5 წელი").
WARRANTY_WORDS = ("გარანტ", "warrant", "guarantee", "гарант")
MAX_BRAND_LENGTH = 40

_TAG = re.compile(r"<[^>]+>")
_LABELLED_LINE = re.compile(r"^\s*[-•*–]?\s*([^:\n]{2,60}?)\s*:\s*(.+?)\s*$")


@dataclass(frozen=True)
class Dimension:
    axis: Axis
    value_mm: float  # for a range ("120-150 cm"), the upper end: the space the product can need
    syntax: Method
    field: str  # e.g. "width" or "additionalProperty: Ширина, см"
    raw: str  # the value as it appears in the source (evidence)
    packed: bool = False  # packed-size words ("package", "შეფუთვა", "упаковка") sit next to it
    min_mm: float | None = None  # the lower end of a range
    note: str | None = None  # e.g. the depth with the door, for a body depth (app/tools/door_depth.py)


@dataclass
class ProductData:
    name: str | None = None
    brand: str | None = None
    model: str | None = None
    mpn: str | None = None
    gtin: str | None = None
    sku: str | None = None
    images: list[str] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)
    dimension_texts: list[str] = field(default_factory=list)  # for the regex parser
    syntaxes: list[Syntax] = field(default_factory=list)  # where data was found

    def identity(self) -> dict[str, str]:
        """The product identifiers, for scans.identity and the verifier."""
        keys = ("brand", "model", "mpn", "gtin", "sku")
        return {k: v for k in keys if (v := getattr(self, k))}


# --- small helpers -----------------------------------------------------------


def _text(value: Any) -> str | None:
    """A clean string from a str, number, {"name": ...} or [first, ...]."""
    if isinstance(value, list):
        return next((t for v in value if (t := _text(v))), None)
    if isinstance(value, dict):
        return _text(value.get("name") or value.get("@value") or value.get("value"))
    if isinstance(value, bool) or value is None:
        return None
    text = html.unescape(str(value)).strip()
    return text or None


_CODE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._\-/ ]{0,38}[A-Za-z0-9])?$")


def clean_code(value: Any) -> str | None:
    """An SKU/MPN-like code, or None for text that isn't one (e.g. '/ თვეში 21 ლარი')."""
    text = _text(value)
    return text if text and _CODE.match(text) else None


def clean_brand(value: Any) -> str | None:
    """A brand name, or None for a warranty note or a sentence posing as one."""
    text = _text(value)
    if not text or len(text) > MAX_BRAND_LENGTH:
        return None
    lowered = text.lower()
    return None if any(w in lowered for w in WARRANTY_WORDS) else text


def gtin_is_valid(digits: str) -> bool:
    """GTIN-8/12/13/14 with a correct GS1 check digit."""
    if not digits.isdigit() or len(digits) not in (8, 12, 13, 14):
        return False
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def clean_gtin(value: Any) -> str | None:
    text = _text(value)
    digits = re.sub(r"[\s\-]", "", text) if text else ""
    return digits if gtin_is_valid(digits) else None


def _types(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type", [])
    values = raw if isinstance(raw, list) else [raw]
    return {str(t).rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1] for t in values}


def _walk(obj: Any) -> Iterator[dict[str, Any]]:
    """Every dict inside obj, depth-first (covers @graph and nesting)."""
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk(item)


def _products(items: list[Any]) -> list[dict[str, Any]]:
    return [node for node in _walk(items) if _types(node) & PRODUCT_TYPES]


def _score(node: dict[str, Any]) -> int:
    """Prefer the node with a name, identifiers and dimensions."""
    keys = ("name", "brand", "sku", "mpn", "image", "additionalProperty", *GTIN_KEYS, *DIMENSION_KEYS)
    return sum(1 for k in keys if node.get(k))


def _images(value: Any, base_url: str) -> list[str]:
    urls: list[str] = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            item = item.get("url") or item.get("contentUrl")
        text = _text(item)
        if text:
            urls.append(urljoin(base_url, text))
    return urls


def _raw(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


# --- dimensions --------------------------------------------------------------


def _quantity_mm(value: Any, label: str = "") -> float | None:
    """A QuantitativeValue, PropertyValue, number or text → mm (None if no known unit)."""
    if isinstance(value, list):
        return _quantity_mm(value[0], label) if len(value) == 1 else None
    if isinstance(value, dict):
        unit = _text(value.get("unitCode")) or _text(value.get("unitText")) or unit_in_label(label)
        inner = _text(value.get("value"))
        known_unit = unit if unit and normalize_unit(unit) else None
        return parse_length(inner, known_unit) if inner else None
    text = _text(value)
    if not text:
        return None
    return parse_length(text, unit_in_label(label))


def _axis_for(name: str) -> Axis | None:
    """The one axis a label names; None for no axis, several, or a packaging label."""
    lowered = name.lower()
    if any(w in lowered for w in PACKAGING_WORDS):
        return None
    matches = [axis for axis, words in AXIS_WORDS.items() if any(w in lowered for w in words)]
    return matches[0] if len(matches) == 1 else None


def _mentions_dimensions(name: str) -> bool:
    lowered = name.lower()
    words = (*DIMENSIONS_WORDS, *(w for ws in AXIS_WORDS.values() for w in ws))
    return any(w in lowered for w in words)


def _description_lines(text: str) -> list[str]:
    """Plain-text lines of a description that may contain HTML."""
    with_breaks = re.sub(r"(?i)<br\s*/?>|</(li|p|div|tr|h\d)>", "\n", text)
    return [line for line in html.unescape(_TAG.sub(" ", with_breaks)).splitlines() if line.strip()]


def _labelled_values(line: str) -> list[tuple[str, str]]:
    """'ბრენდი: ARSHIA მოდელი: 287674008' → [('ბრენდი', 'ARSHIA'), ('მოდელი', '287674008')].

    Every "word:" starts a new pair; the value runs to the next "word:" or the end.
    """
    matches = list(_ANY_LABEL.finditer(line))
    pairs = []
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(line)
        pairs.append((match.group(1).lower(), line[match.end():end].strip()))
    return pairs


def description_identity(text: str) -> dict[str, str]:
    """Brand and model from description lines such as 'მწარმოებელი: MIDEA მოდელი: MERD86FGG01'."""
    found: dict[str, str] = {}
    for line in _description_lines(text):
        for label, value in _labelled_values(line):
            if label in BRAND_LABELS and "brand" not in found and (brand := clean_brand(value)):
                found["brand"] = brand
            elif label in MODEL_LABELS and "model" not in found and (model := clean_code(value)):
                found["model"] = model
    return found


def description_dimensions(text: str, syntax: Method) -> tuple[list[Dimension], list[str]]:
    """'სიმაღლე: 170 სმ' style lines: one axis label, a colon, one length."""
    found: list[Dimension] = []
    texts: list[str] = []
    for line in _description_lines(text):
        match = _LABELLED_LINE.match(line)
        if not match:
            continue
        label, value = match.groups()
        axis = _axis_for(label)
        mm = parse_length(value, unit_in_label(label)) if axis else None
        if axis and mm:
            found.append(Dimension(axis, mm, syntax, f"description: {label}", line.strip()))
        elif _mentions_dimensions(label):
            texts.append(line.strip())
    return found, texts


def _dimensions(node: dict[str, Any], syntax: Method) -> tuple[list[Dimension], list[str]]:
    found: list[Dimension] = []
    texts: list[str] = []
    for axis in DIMENSION_KEYS:
        if (value := node.get(axis)) is not None:
            mm = _quantity_mm(value)
            if mm:
                found.append(Dimension(axis, mm, syntax, axis, _raw(value)))
            elif _text(value):
                texts.append(f"{axis}: {_raw(value)}")
    props = node.get("additionalProperty") or []
    for prop in props if isinstance(props, list) else [props]:
        if not isinstance(prop, dict):
            continue
        name = _text(prop.get("name")) or ""
        axis = _axis_for(name)
        mm = _quantity_mm(prop, name) if axis else None
        if axis and mm:
            found.append(Dimension(axis, mm, syntax, f"additionalProperty: {name}", _raw(prop.get("value"))))
        elif _mentions_dimensions(name):
            texts.append(f"{name}: {_raw(prop.get('value'))}")
    if description := _text(node.get("description")):
        more, more_texts = description_dimensions(description, syntax)
        found += more
        texts += more_texts
    return found, texts


# --- main entry point --------------------------------------------------------


def _add_unique_dimensions(product: ProductData, dims: list[Dimension]) -> None:
    """Keep the first source of each (axis, value); different values are all kept for the verifier."""
    seen = {(d.axis, d.value_mm) for d in product.dimensions}
    for d in dims:
        if (d.axis, d.value_mm) not in seen:
            seen.add((d.axis, d.value_mm))
            product.dimensions.append(d)


def _fill_identity(product: ProductData, node: dict[str, Any], base_url: str) -> None:
    product.name = product.name or _text(node.get("name"))
    product.brand = product.brand or clean_brand(node.get("brand")) or clean_brand(node.get("manufacturer"))
    product.model = product.model or _text(node.get("model"))
    if not (product.brand and product.model) and (description := _text(node.get("description"))):
        from_text = description_identity(description)
        product.brand = product.brand or from_text.get("brand")
        product.model = product.model or from_text.get("model")
    product.mpn = product.mpn or clean_code(node.get("mpn"))
    product.sku = product.sku or clean_code(node.get("sku"))
    if not product.gtin:
        product.gtin = next((g for k in GTIN_KEYS if (g := clean_gtin(node.get(k)))), None)
    product.images += [u for u in _images(node.get("image"), base_url) if u not in product.images]


def _fill_from_opengraph(product: ProductData, og: dict[str, Any], base_url: str) -> None:
    product.name = product.name or _text(og.get("og:title"))
    product.brand = product.brand or clean_brand(og.get("product:brand"))
    product.sku = product.sku or clean_code(og.get("product:retailer_item_id"))
    product.gtin = product.gtin or clean_gtin(og.get("product:gtin") or og.get("product:upc") or og.get("product:ean"))
    for key in ("og:image", "og:image:secure_url", "og:image:url"):
        product.images += [u for u in _images(og.get(key), base_url) if u not in product.images]


def _extract(html_text: str, base_url: str) -> dict[str, list[Any]]:
    return extruct.extract(
        html_text,
        base_url=base_url,
        syntaxes=["json-ld", "microdata", "opengraph"],
        uniform=True,
        errors="ignore",
    )


def extract_product(html_text: str, base_url: str) -> ProductData:
    """Product identity, images and dimensions from a page's structured data."""
    data = _extract(html_text, base_url)
    product = ProductData()
    nodes: list[tuple[Syntax, dict[str, Any]]] = [
        (syntax, node) for syntax in ("json-ld", "microdata") for node in _products(data.get(syntax, []))
    ]
    # The main product first (stable: JSON-LD wins ties), then the rest for gaps.
    nodes.sort(key=lambda pair: -_score(pair[1]))
    for syntax, node in nodes:
        if product.name and _text(node.get("name")) not in (None, product.name):
            continue  # a different product (e.g. "related products")
        _fill_identity(product, node, base_url)
        dims, texts = _dimensions(node, syntax)
        _add_unique_dimensions(product, dims)
        product.dimension_texts += [t for t in texts if t not in product.dimension_texts]
        if syntax not in product.syntaxes:
            product.syntaxes.append(syntax)
    for og in data.get("opengraph", []):
        before = (product.name, len(product.images))
        _fill_from_opengraph(product, og, base_url)
        if (product.name, len(product.images)) != before and "opengraph" not in product.syntaxes:
            product.syntaxes.append("opengraph")
    return product
