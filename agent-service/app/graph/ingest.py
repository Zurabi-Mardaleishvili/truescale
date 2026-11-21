"""parse_structured's rules (plan section 3.2): no network, no LLM, so eval scripts run them too.

Sources are tried in order: platform API → JSON-LD/microdata → regex on text
→ Haiku. A later source only fills axes the earlier ones left empty, and the
search stops as soon as the Fit Box is complete. Within the regex step one
match is used whole (one match = one size on the page); matches are never
mixed, and a packed size is used only when nothing else fits.

The node adds the two steps that need I/O: the platform API request and Haiku.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, TypedDict

from app.db.queries import TraceKind
from app.graph.dims import assemble_dims, to_candidate
from app.graph.state import Candidate, Dims
from app.tools.door_depth import door_note, with_door
from app.tools.identity import merge_identity, text_identity
from app.tools.jsonld import Dimension, ProductData, extract_product
from app.tools.page_text import visible_text
from app.tools.platforms import PlatformPage, PlatformProduct, detect_platform, embedded_shopify_product, platform_product
from app.tools.regex_dims import TextMatch, find_dimensions, to_dimensions
from app.tools.variants import Variants, read_variants, selected_size, size_labels

AGREE_TOLERANCE = 0.02  # plan 3.5: "two sources agree within 2%"
MAX_REGEX_MATCHES = 4  # regex matches shown as evidence besides the chosen one
BOX_AXES = frozenset({"width", "depth", "length"})
PLATFORM_NAMES = {"shopify": "Shopify", "woocommerce": "WooCommerce"}
ROUND_TOLERANCE = 0.01  # two horizontal sides this close count as equal
ROUND_WORDS = re.compile(r"(?i:[Ø⌀∅]|\bround\b|кругл\w*|მრგვალ\w*)")
SHAPE_LINE = re.compile(r"(?im)^\s*(?:shape|form|форма|ფორმა)\s*:\s*(.+)$")


@dataclass(frozen=True)
class SourcedMatch:
    match: TextMatch
    where: str  # "page text", "store API text", ...


class SizeOption(TypedDict):
    label: str | None  # the variant it's listed for ("Full/Queen"), when the page says
    dims: Dims
    evidence: str


@dataclass
class Selection:
    values: dict[str, Dimension] = field(default_factory=dict)  # axis → the value in the dims
    considered: list[Dimension] = field(default_factory=list)  # everything from the sources tried
    notes: list[tuple[TraceKind, str]] = field(default_factory=list)  # for the trace
    # A product with variants whose page lists one size per variant, none tied to the selected
    # variant: every complete size, for the confirm form (the verifier warns about them).
    size_options: list[SizeOption] = field(default_factory=list)

    def mm(self) -> dict[str, float]:
        return {axis: d.value_mm for axis, d in self.values.items()}

    def complete(self) -> bool:
        dims, missing = assemble_dims(self.mm())
        return dims is not None and not missing

    def candidates(self, source_url: str) -> list[Candidate]:
        """Every value considered, once per (axis, value); for a chosen value, its chosen source."""
        chosen_ids = {id(d) for d in self.values.values()}
        chosen_keys = {(d.axis, d.value_mm) for d in self.values.values()}
        seen: set[tuple[str, float]] = set()
        out = []
        for d in self.considered:
            key, is_chosen = (d.axis, d.value_mm), id(d) in chosen_ids
            if key in seen or (key in chosen_keys and not is_chosen):
                continue
            seen.add(key)
            out.append(to_candidate(d, source_url, chosen=is_chosen))
        return out


def _mm_text(value: float) -> str:
    return f"{round(value, 1):g} mm"


# --- structured sources (platform, JSON-LD) ------------------------------------------


def _door(d: Dimension) -> bool:
    return with_door(d.axis, d.field, d.raw)


def add_structured(selection: Selection, dimensions: Iterable[Dimension]) -> None:
    """Fill empty axes with the first value per axis (unpacked values, then body depths, first); note conflicts.

    An appliance's depth with the door doesn't conflict with its body depth: it
    becomes a note on the body depth (app/tools/door_depth.py).
    """
    dims = list(dimensions)
    selection.considered += dims
    conflicted: set[str] = set()
    for d in sorted(dims, key=lambda d: (d.packed, _door(d))):
        if d.axis not in selection.values:
            selection.values[d.axis] = d
        elif _door(d) and not _door(chosen := selection.values[d.axis]) and chosen.syntax == d.syntax:
            _add_note(selection, chosen, door_note(d.value_mm))
        elif selection.values[d.axis].value_mm != d.value_mm and selection.values[d.axis].syntax == d.syntax:
            conflicted.add(d.axis)
    for axis in sorted(conflicted):
        chosen = selection.values[axis]
        selection.notes.append(("warning", f"The page gives more than one {axis}; using {_mm_text(chosen.value_mm)}"))


def _add_note(selection: Selection, chosen: Dimension, note: str) -> None:
    """Put the note on the chosen value (Dimension is frozen: swap it in both lists)."""
    noted = replace(chosen, note=f"{chosen.note}; {note}" if chosen.note else note)
    selection.values[chosen.axis] = noted
    selection.considered = [noted if d is chosen else d for d in selection.considered]
    selection.notes.append(("decision", f"Using the body {chosen.axis} {_mm_text(chosen.value_mm)}; {note}"))


# --- regex matches -------------------------------------------------------------------


def _agrees(a: float, b: float) -> bool:
    return abs(a - b) <= AGREE_TOLERANCE * max(a, b)


def compatible(match: TextMatch, values: Mapping[str, Dimension]) -> bool:
    """Adds an axis, agrees on shared axes, and doesn't mix a cylinder with a box."""
    axes = set(match.by_axis())
    if not axes - set(values):
        return False
    if ("diameter" in values and axes & BOX_AXES) or (BOX_AXES & set(values) and "diameter" in axes):
        return False
    return all(_agrees(v.max_mm, values[axis].value_mm) for axis, v in match.by_axis().items() if axis in values)


def pick_match(matches: list[SourcedMatch], values: Mapping[str, Dimension]) -> SourcedMatch | None:
    """Unpacked first, then the most axes filled, then axes the page names over an assumed order, then first.

    hoff.ru: the title's "80х75х80 см" (order assumed) loses to "Размер (ШхВхГ): 80х75х80 см" (order given).
    """
    usable = [m for m in matches if m.match.axes_known and compatible(m.match, values)]
    if not usable:
        return None
    return min(
        usable,
        key=lambda m: (
            m.match.packed,
            -len(set(m.match.by_axis()) - set(values)),
            m.match.order == "assumed",
            matches.index(m),
        ),
    )


def _quote(match: TextMatch, limit: int = 60) -> str:
    text = " ".join(match.evidence.split())
    return f"“{text if len(text) <= limit else text[:limit - 1] + '…'}”"


def complete_sizes(matches: list[SourcedMatch]) -> list[SourcedMatch]:
    """Unpacked matches that alone give a complete Fit Box, one per distinct size, in page order."""
    out: list[SourcedMatch] = []
    seen: set[tuple[tuple[str, float], ...]] = set()
    for m in matches:
        if m.match.packed or not m.match.axes_known:
            continue
        values = {axis: v.max_mm for axis, v in m.match.by_axis().items()}
        dims, missing = assemble_dims(values)
        key = tuple(sorted((a, round(v, 1)) for a, v in values.items()))
        if dims and not missing and key not in seen:
            seen.add(key)
            out.append(m)
    return out


def variant_match(selection: Selection, matches: list[SourcedMatch], variants: Variants | None) -> SourcedMatch | None:
    """For a product with variants and several sizes: the size listed for the selected variant.

    When none can be tied to it, every size goes to selection.size_options (and
    the caller falls back to its usual pick). None when there's nothing to decide.
    """
    sizes = complete_sizes(matches)
    if variants is None or len(sizes) < 2 or selection.values:
        return None
    quotes = [m.match.evidence for m in sizes]
    if (index := selected_size(variants, quotes)) is not None:
        chosen = sizes[index]
        selection.notes.append(("decision", f"The page lists {len(sizes)} sizes, one per variant; using the one for "
                                            f"the selected variant “{variants.selected_title}”: {_quote(chosen.match)}"))
        return chosen
    for m, label in zip(sizes, size_labels(variants, quotes)):
        dims, _ = assemble_dims({axis: v.max_mm for axis, v in m.match.by_axis().items()})
        selection.size_options.append({"label": label, "dims": dims, "evidence": " ".join(m.match.evidence.split())})  # type: ignore[typeddict-item]
    selection.notes.append(("warning", f"The page lists {len(sizes)} sizes for different variants and none could be "
                                       "tied to the selected one; showing them all"))
    return None


def add_regex(selection: Selection, matches: list[SourcedMatch], variants: Variants | None = None) -> None:
    """Fill empty axes from the best text match (the selected variant's, when the page says), and say why."""
    by_variant = variant_match(selection, matches, variants)
    best = by_variant or pick_match(matches, selection.values)
    others = [m for m in matches if m is not best and m.match.axes_known][:MAX_REGEX_MATCHES]
    for other in others:
        selection.considered += to_dimensions(other.match, where=other.where)
    if best is None:
        return
    dims = to_dimensions(best.match, where=best.where)
    selection.considered += dims
    for d in dims:
        selection.values.setdefault(d.axis, d)

    quote = _quote(best.match)
    if best.match.packed:
        selection.notes.append(("warning", f"Only a packed size was found ({quote}, near “{best.match.size_word}”)"))
    elif by_variant is None and not selection.size_options and any(
        not m.match.packed and m.match.values != best.match.values for m in others
    ):
        selection.notes.append(("warning", f"The page lists more than one size; using {quote}"))
    if best.match.order == "assumed":
        selection.notes.append(("decision", f"Read {quote} as width × depth × height"))


def describe_unlabelled(matches: list[SourcedMatch]) -> str | None:
    """A trace note for sizes whose axes the text doesn't say ("120 x 60 cm")."""
    pairs = [m for m in matches if not m.match.axes_known]
    if not pairs:
        return None
    return f"Also saw {_quote(pairs[0].match)} without axis labels; not used"


# --- the whole page ------------------------------------------------------------------------


@dataclass(frozen=True)
class PageAnalysis:
    product: ProductData
    text: str
    platform: PlatformPage | None
    embedded: dict[str, Any] | None  # Shopify product JSON found in the page
    variants: Variants | None = None  # the product's variants and the selected one (Shopify)


def analyse_page(html: str, url: str) -> PageAnalysis:
    """Everything read from the HTML itself. CPU-bound: the node runs it in a thread."""
    platform = detect_platform(html, url)
    embedded = embedded_shopify_product(html, platform.handle) if platform and platform.platform == "shopify" else None
    variants = read_variants(html, url)  # None without Shopify's analytics meta
    return PageAnalysis(extract_product(html, url), visible_text(html), platform, embedded, variants)


def text_sources(platform: PlatformProduct | None, product: ProductData, text: str) -> list[tuple[str, str]]:
    """Texts for the regex parser, most specific first, each with a name for the evidence."""
    sources: list[tuple[str, str]] = []
    if platform:
        where = f"{PLATFORM_NAMES[platform.platform]} product data"
        sources += [(t, where) for t in platform.dimension_texts]
    sources += [(t, "structured data") for t in product.dimension_texts]
    sources.append((text, "page text"))
    return sources


def text_matches(sources: list[tuple[str, str]]) -> list[SourcedMatch]:
    return [SourcedMatch(match, where) for text, where in sources for match in find_dimensions(text)]


def regex_summary(matches: list[SourcedMatch]) -> str:
    if not matches:
        return "No sizes in the page text"
    count = len(matches)
    packed = sum(m.match.packed for m in matches)
    note = f" ({packed} packed)" if packed else ""
    return f"Found {count} size{'s' if count != 1 else ''} in the text{note}"


def round_evidence(name: str | None, text: str) -> str | None:
    """Why the product looks round: 'Ø 65 cm' or 'round' in its name, or a 'Форма: Круглая' line."""
    if name and ROUND_WORDS.search(name):
        return name
    for match in SHAPE_LINE.finditer(text):
        if ROUND_WORDS.search(match.group(1)):
            return match.group(0).strip()
    return None


def apply_round_shape(selection: Selection, name: str | None, text: str) -> None:
    """Two equal horizontal sides on a round product: a cylinder ("Width 65, Length 65" + "Ø 65 cm")."""
    if "diameter" in selection.values:
        return
    sides = [selection.values[a] for a in sorted(BOX_AXES) if a in selection.values]
    if len(sides) != 2 or abs(sides[0].value_mm - sides[1].value_mm) > ROUND_TOLERANCE * sides[0].value_mm:
        return
    if (why := round_evidence(name, text)) is None:
        return
    side = sides[0]
    for axis in BOX_AXES:
        selection.values.pop(axis, None)
    diameter = replace(side, axis="diameter", field=f"{side.field} (equal sides on a round product)")
    selection.values["diameter"] = diameter
    selection.considered.append(diameter)
    selection.notes.append(("decision", f"Equal sides and a round shape (“{why[:60]}”): read as a cylinder"))


def run_rules(analysis: PageAnalysis, platform: PlatformProduct | None) -> Selection:
    """Platform data → JSON-LD → regex, each only while the Fit Box is incomplete. CPU-bound."""
    selection = _run_sources(analysis, platform)
    apply_round_shape(selection, analysis.product.name or (platform.name if platform else None), analysis.text)
    return selection


def _run_sources(analysis: PageAnalysis, platform: PlatformProduct | None) -> Selection:
    selection = Selection()
    if platform:
        add_structured(selection, platform.dimensions)
    if not selection.complete():
        add_structured(selection, analysis.product.dimensions)
    if not selection.complete():
        matches = text_matches(text_sources(platform, analysis.product, analysis.text))
        selection.notes.append(("tool_result", regex_summary(matches)))
        add_regex(selection, matches, analysis.variants)
        if not selection.values and (note := describe_unlabelled(matches)):
            selection.notes.append(("decision", note))
    return selection


def page_identity(analysis: PageAnalysis, platform: PlatformProduct | None) -> dict[str, str]:
    """Brand, model, MPN, GTIN, SKU: platform data, then structured data, then "label: value" text."""
    return merge_identity(
        platform.identity() if platform else {},
        analysis.product.identity(),
        text_identity(platform.description) if platform else {},
        text_identity(analysis.text),
    )


def offline_result(html: str, url: str, api_payload: Any = None) -> dict[str, Any]:
    """What the rules read from a saved page (and saved API answer): the eval fixtures' snapshot."""
    analysis = analyse_page(html, url)
    payload = analysis.embedded if analysis.embedded is not None else api_payload
    platform = platform_product(analysis.platform, payload, url) if analysis.platform and payload else None
    selection = run_rules(analysis, platform)
    dims, missing = assemble_dims(selection.mm())
    return {
        "name": analysis.product.name or (platform.name if platform else None),
        "platform": analysis.platform.platform if analysis.platform else None,
        "identity": page_identity(analysis, platform),
        "dims": dims,
        "missing": missing,
        "chosen": [
            {"axis": c["axis"], "value_mm": c["value_mm"], "method": c["method"], "evidence": c["evidence"]}
            for c in selection.candidates(url) if c["chosen"]
        ],
    }
