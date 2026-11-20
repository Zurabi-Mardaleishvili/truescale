"""Product identity: brand, model number, MPN, GTIN and SKU (plan section 3.2).

Structured sources (platform API, JSON-LD) already give most of it. This module
reads "label: value" lines in page text ("Brand: Acme", "Артикул: 12345",
"მოდელი: MERD86FGG01", "EAN: 4006381333931") and merges sources, first one wins.
The research agent and the verifier match external pages on these identifiers.
"""

import re
from collections.abc import Mapping

from app.tools.jsonld import clean_brand, clean_code, clean_gtin

IDENTITY_KEYS = ("brand", "model", "mpn", "gtin", "sku")

# Lowercase labels per field. A label counts only when a colon follows it, so
# "მწარმოებელი ქვეყანა:" (country of manufacture) is not a brand.
LABELS: dict[str, tuple[str, ...]] = {
    "brand": ("brand", "manufacturer", "make", "бренд", "производитель", "торговая марка", "марка",
              "ბრენდი", "მწარმოებელი", "მარკა"),
    "model": ("model", "model number", "model no", "model no.", "model #", "модель", "მოდელი"),
    "mpn": ("mpn", "part number", "manufacturer part number", "part no", "part no."),
    "sku": ("sku", "item code", "product code", "item number", "артикул", "код товара", "код",
            "კოდი", "არტიკული", "პროდუქტის კოდი"),
    "gtin": ("gtin", "ean", "ean-13", "ean13", "upc", "barcode", "штрихкод", "штрих-код", "штрих код",
             "შტრიხკოდი", "შტრიხ-კოდი", "ბარკოდი"),
}
_LABEL_FIELD = {label: key for key, labels in LABELS.items() for label in labels}
_LABEL_PATTERN = "|".join(sorted(map(re.escape, _LABEL_FIELD), key=len, reverse=True))
# "Brand: Acme Model: X1" → the value of "Brand" stops where the next label starts.
_KNOWN_LABEL = re.compile(rf"(?<![\w-])(?i:{_LABEL_PATTERN})\s*[:：]\s*")
_ANY_LABEL = re.compile(r"(?<![\w-])[^\s:：|]{2,20}\s*[:：]\s*")
_VALUE_END = re.compile(r"\s+\|\s+|\s{2,}")
MAX_LINE = 300  # longer lines are prose, not "label: value" specs
# "Страна производитель:" / "Country of manufacture:" name a country, not a brand.
BLOCKING_WORDS = frozenset({"страна", "country", "of"})


def _clean(key: str, value: str) -> str | None:
    if key == "brand":
        return clean_brand(value)
    if key == "gtin":
        return clean_gtin(value)
    code = clean_code(value)
    if code:
        return code
    # "MERD86FGG01 კლასი A+" → the first token, if it looks like a code
    first = value.split()[0] if value.split() else ""
    return first if any(c.isdigit() for c in first) and clean_code(first) else None


def _pairs(line: str) -> list[tuple[str, str]]:
    """Known labels on a line and the text after each, up to the next label of any kind."""
    pairs = []
    for match in _KNOWN_LABEL.finditer(line):
        before = line[:match.start()].split()
        if before and before[-1].lower().strip("-") in BLOCKING_WORDS:
            continue
        rest = line[match.end():]
        # The known label first: in "Acme Model number: X" the next label is "Model number", not "number".
        starts = [m.start() for pattern in (_KNOWN_LABEL, _ANY_LABEL) if (m := pattern.search(rest))]
        value = rest[:min(starts)] if starts else rest
        value = _VALUE_END.split(value, maxsplit=1)[0]
        label = re.sub(r"\s*[:：]\s*$", "", match.group()).lower()
        pairs.append((_LABEL_FIELD[label], value.strip(" ,;.")))
    return pairs


def text_identity(text: str) -> dict[str, str]:
    """Identity fields from "label: value" lines; the first value of each field wins."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        if len(line) > MAX_LINE:
            continue
        for key, value in _pairs(line):
            if key not in found and value and (clean := _clean(key, value)):
                found[key] = clean
    return found


def merge_identity(*sources: Mapping[str, str | None]) -> dict[str, str]:
    """One identity from several sources, in priority order: the first value of each field wins."""
    merged: dict[str, str] = {}
    for source in sources:
        for key in IDENTITY_KEYS:
            if key not in merged and (value := source.get(key)):
                merged[key] = value
    return {key: merged[key] for key in IDENTITY_KEYS if key in merged}
