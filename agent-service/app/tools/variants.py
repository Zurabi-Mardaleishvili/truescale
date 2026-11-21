"""Product variants on a store page, and which listed size belongs to the selected variant.

A product with variants (bed sizes, table lengths) often lists one size per
variant, all in the page text. The Fit Box must use the size of the variant
the shopper is looking at.

Shopify pages carry their variants in the standard ShopifyAnalytics meta
(`var meta = {"product": {"variants": [...]}}`, each with a public_title like
"Full/Queen + Headboard / Walnut / Black") and the selected one in the URL
(`?variant=<id>`) or, failing that, in the "Viewed Product" analytics event
(`"variantId": <id>`).

To tie a size to a variant we take, in the page's HTML, the nearest option
value before the size (themes put the variant's name, or a script naming it,
just before its size block). The labels must all come from one option
(e.g. Size), and the size whose label is the selected variant's value for
that option wins. Anything less certain returns None: the caller lists all
sizes instead of guessing.
"""

import html as html_lib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

LABEL_WINDOW = 5_000  # characters of HTML before a size searched for its variant label
_META = re.compile(r"var meta = (\{.*?\});\s")  # one line in the page
_VIEWED = re.compile(r'"Viewed Product",\s*\{[^}]*?"variantId":\s*"?(\d+)')


@dataclass(frozen=True)
class Variants:
    """A product's variants: the option values at each position, and the selected variant's values."""

    options: tuple[frozenset[str], ...]  # position → every value it takes (Size, Colour, ...)
    selected: tuple[str, ...] | None  # the selected variant's option values, by position
    selected_title: str | None
    html: str  # the page HTML with entities decoded, for finding labels

    def label_pattern(self) -> re.Pattern[str]:
        values = sorted({v for vs in self.options for v in vs}, key=len, reverse=True)  # "Full/Queen + Headboard" first
        return re.compile("|".join(re.escape(v) for v in values))


def _split(title: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in title.split(" / "))


def read_variants(html: str, url: str) -> Variants | None:
    """Shopify variants from the ShopifyAnalytics meta; None for a page with one variant or none."""
    page = html_lib.unescape(html)
    found = _META.search(page)
    if not found:
        return None
    try:
        variants = json.loads(found.group(1))["product"]["variants"]
    except (ValueError, KeyError, TypeError):
        return None
    titles = {str(v.get("id")): v.get("public_title") or "" for v in variants if isinstance(v, dict)}
    split = [_split(t) for t in titles.values() if t]
    if len(split) < 2 or len({len(s) for s in split}) != 1:
        return None
    options = tuple(frozenset(s[i] for s in split) for i in range(len(split[0])))
    selected_id = (parse_qs(urlsplit(url).query).get("variant") or [None])[0]
    if selected_id is None and (viewed := _VIEWED.search(page)):
        selected_id = viewed.group(1)
    title = titles.get(str(selected_id)) if selected_id else None
    return Variants(options, _split(title) if title else None, title or None, page)


def _label(variants: Variants, pattern: re.Pattern[str], quote: str) -> tuple[int, str] | None:
    """(option position, value) of the nearest option value before the quote's first appearance in the HTML."""
    at = variants.html.find(quote)
    if at < 0:
        return None
    hits = list(pattern.finditer(variants.html, max(0, at - LABEL_WINDOW), at))
    if not hits:
        return None
    value = hits[-1].group()
    positions = [i for i, values in enumerate(variants.options) if value in values]
    return (positions[0], value) if len(positions) == 1 else None


def size_labels(variants: Variants, quotes: Sequence[str]) -> list[str | None]:
    """Each size's variant label (an option value), or None where it has none."""
    pattern = variants.label_pattern()
    return [label[1] if (label := _label(variants, pattern, q)) else None for q in quotes]


def selected_size(variants: Variants, quotes: Sequence[str]) -> int | None:
    """The index of the size listed for the selected variant, or None when that isn't certain.

    Every size must have a label, all labels must come from the same option,
    and exactly one size must carry the selected variant's value for it.
    """
    if variants.selected is None:
        return None
    pattern = variants.label_pattern()
    labels = [_label(variants, pattern, q) for q in quotes]
    if any(label is None for label in labels) or len({label[0] for label in labels}) != 1:  # type: ignore[index]
        return None
    position = labels[0][0]  # type: ignore[index]
    wanted = variants.selected[position]
    hits = [i for i, label in enumerate(labels) if label[1] == wanted]  # type: ignore[index]
    return hits[0] if len(hits) == 1 else None
