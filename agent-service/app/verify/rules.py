"""The verifier's deterministic rules (plan section 3.4). Pure functions, no I/O.

- quote_in_source: the evidence quote appears in the source text, compared
  after normalising whitespace, case, punctuation and unit spellings
  ("60 сm", "60см" and "60 cm" are the same).
- conversion: the value in mm is a number of the quote, in the quote's unit.
- packed_check: packed-size words (English, Georgian, Russian) next to the
  numbers; flat-pack ("unassembled", "ასაწყობი") counts as packed.
- conflicts / corroborated: independent sources disagreeing or agreeing
  (within 2%) on each side of the Fit Box.
- identifier_check: an external source names the product's model number or GTIN.
- norms_check: the size is within the category's plausible ranges and aspect
  ratios (category from app/rag/norms.py); without a category nothing is checked.
- unit_assumed: a size read from a dimension drawing that prints no unit
  anywhere (the reader guessed mm or cm: a warning).

Dimension drawings (method "diagram"): the source is the image, its source
text is what the reader saw printed on it, and the page the image is on
(page_url) decides whether it is external and is searched for the model.

The LLM judge (app/verify/judge.py) gets only what these rules can't decide.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from app.graph.state import Candidate
from app.tools.dimensions import MM_PER_UNIT, NUMBER_PATTERN, UNIT_CODES, UNITS_PATTERN, normalize_unit
from app.tools.regex_dims import ASSEMBLED, PACKED
from app.tools.urls import domain_of, same_page_key

AGREE_WITHIN = 0.02  # plan 3.5: two sources agree within 2%
CANONICAL_UNIT = {1.0: "mm", 10.0: "cm", 100.0: "dm", 1000.0: "m", 25.4: "in", 304.8: "ft"}
QUOTE_UNITS = ("mm", "cm", "m", "in", "ft")
CONTEXT_CHARS = 150  # around the quote in the source text, for size words
HORIZONTAL = ("width", "depth", "length")


# --- normalising -------------------------------------------------------------------------------

_INCH_MARKS = re.compile(r"[″”“\"]|''")
_TIMES = re.compile(r"(?<=\d)\s*[x×хX*]\s*(?=\d)")  # Latin x, ×, Cyrillic х, *
_UNIT_WORD = re.compile(rf"(?<![^\W\d_])({UNITS_PATTERN})(?![^\W\d_])", re.IGNORECASE)


def canonical_unit(unit: str) -> str | None:
    """'см', 'სმ', 'centimetres', 'CMT' → 'cm'; None if it isn't a length unit."""
    key = normalize_unit(unit)
    return None if key is None else CANONICAL_UNIT.get(float(MM_PER_UNIT[key]))


def normalise(text: str) -> str:
    """Lowercase, one spelling per unit, ' x ' between numbers, punctuation and runs of space as one space."""
    text = _INCH_MARKS.sub(' " ', text.casefold())
    text = _TIMES.sub(" x ", text)
    text = re.sub(r"(?<=\d)(?=[^\W\d_])", " ", text)  # "60см" → "60 см"
    text = _UNIT_WORD.sub(lambda m: canonical_unit(m.group(1)) or m.group(1), text)
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)  # decimal comma
    text = re.sub(r'[^\w."]+', " ", text).replace("_", " ")
    return " ".join(text.split())


def quote_in_source(quote: str, text: str) -> bool:
    return bool(normalise(quote)) and normalise(quote) in normalise(text)


def context_around(quote: str, text: str, chars: int = CONTEXT_CHARS) -> str | None:
    """The normalised source text around the quote, or None if the quote isn't in it."""
    norm_text, norm_quote = normalise(text), normalise(quote)
    at = norm_text.find(norm_quote) if norm_quote else -1
    if at < 0:
        return None
    return norm_text[max(0, at - chars): at + len(norm_quote) + chars]


# --- numbers and units ---------------------------------------------------------------------------

_FRACTION = re.compile(r"(\d+)\s+(\d+)/(\d+)")  # 21 5/8
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SPACED_THOUSANDS = re.compile(r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\d.,])")  # "1 853" mm
_INCH_AFTER_NUMBER = re.compile(r"\d\s*(?:[″”\"]|'')")
_UNIT_CODE = re.compile(r"\b(" + "|".join(UNIT_CODES) + r")\b")  # schema.org unitCode: "CMT", "MMT", "INH"


def numbers_in(text: str) -> set[float]:
    """Every number a quote states: decimals with a point or comma, thousands separators (also "1 853"),
    mixed fractions. A spaced group adds the joined number; its parts stay too ("28 450" may be two numbers)."""
    found: set[float] = set()
    for match in _NUMBER.findall(text):
        separators = match.count(",") + match.count(".")
        found.add(float(match.replace(",", "")) if separators > 1 else float(match.replace(",", ".")))
        if "," in match:
            found.add(float(match.replace(",", "")))  # 1,200 mm
    for match in _SPACED_THOUSANDS.findall(text):
        found.add(float(re.sub(r"\D", "", match)))
    for whole, num, den in _FRACTION.findall(text):
        if int(den):
            found.add(int(whole) + int(num) / int(den))
    return found


def quote_units(quote: str) -> set[str]:
    """The length units a quote names ('84.7 × 59.6 cm', 'Dimensions (cm):', '16” W')."""
    units = {u for m in _UNIT_WORD.finditer(quote) if (u := canonical_unit(m.group(1)))}
    units |= {UNIT_CODES[m.group(1)] for m in _UNIT_CODE.finditer(quote)}
    if _INCH_AFTER_NUMBER.search(quote):
        units.add("in")
    return units


def _matches(value: float, numbers: Iterable[float]) -> bool:
    return any(abs(value - n) <= max(0.01 * n, 0.051) for n in numbers)


def stated_in(value_mm: float, numbers: set[float], units: Iterable[str] = QUOTE_UNITS) -> bool:
    """True when the value, in one of the units, is a number of the quote (within rounding)."""
    return any(_matches(value_mm / MM_PER_UNIT[u], numbers) for u in units)


Conversion = Literal["ok", "mismatch"]


def conversion(value_mm: float, quote: str, unit: str | None = None) -> Conversion:
    """Is value_mm one of the quote's numbers in the quote's unit (or the stated unit)?

    A quote without a unit ("Height: 75" under a "(cm)" heading) is checked
    against every length unit: the number must still be there.
    """
    units = quote_units(quote)
    if unit and (canonical := canonical_unit(unit)):
        units.add(canonical)
    return "ok" if stated_in(value_mm, numbers_in(quote), units or QUOTE_UNITS) else "mismatch"


# --- packed or assembled ----------------------------------------------------------------------------

PackedKind = Literal["packed", "assembled", "unclear", "none"]


@dataclass(frozen=True)
class PackedCheck:
    kind: PackedKind
    word: str | None = None
    decided: bool = True  # False: only the LLM judge can tell (packed words nearby, or both kinds)

    @property
    def warning(self) -> bool:
        return self.kind in ("packed", "unclear")


def size_words(text: str) -> tuple[list[str], list[str]]:
    """(packed words, assembled words) in the text; an assembled phrase masks the packed word inside it."""
    assembled = [(m.start(), m.end(), m.group()) for m in ASSEMBLED.finditer(text)]
    packed = [m.group() for m in PACKED.finditer(text) if not any(s <= m.start() < e for s, e, _ in assembled)]
    return packed, [w for _, _, w in assembled]


def packed_check(candidate: Mapping[str, object], context: str | None = None) -> PackedCheck:
    """Packed-size words in the candidate's own label and quote decide; words only nearby need the judge."""
    if candidate.get("packed"):
        return PackedCheck("packed", "packed-size words next to it on the page")
    own = f"{candidate.get('field', '')} {candidate.get('evidence', '')}"
    packed, assembled = size_words(own)
    if packed and assembled:
        return PackedCheck("unclear", packed[0], decided=False)
    if packed:
        return PackedCheck("packed", packed[0])
    if assembled:
        return PackedCheck("assembled", assembled[0])
    if context:
        near_packed, near_assembled = size_words(context)
        if near_packed and not near_assembled:
            return PackedCheck("unclear", near_packed[0], decided=False)
        if near_assembled and not near_packed:
            return PackedCheck("assembled", near_assembled[0])
        if near_packed:
            return PackedCheck("unclear", near_packed[0], decided=False)
    return PackedCheck("none")


# --- extended or standard size ---------------------------------------------------------------------------

# An extendable table, a sofa bed, a folding desk: the extended (unfolded) size is not the
# product as it usually stands. Words describing the product type ("extendable", "раздвижной",
# "გასაშლელი") don't count: only words saying these numbers are the extended size.
EXTENDED = re.compile(
    r"(?i:\b(?:extended|unfolded|expanded|opened out|fully open(?:ed)?)\b"
    r"|\bwith (?:the )?(?:leaf|leaves|extensions?|insert)\b"
    r"|разложенн\w*|в разложенном\b|раздвинут\w*|в раздвинутом\b|развернут\w*|развёрнут\w*"
    r"|в открытом виде|с раскладкой"
    r"|გაშლილ\w*|გაშლისას|გაფართოებულ\w*|გაშლის\s+შემდეგ)"
)
# Wording for the standard size; it masks an extended word inside it ("в сложенном виде").
STANDARD = re.compile(
    r"(?i:(?<!un)\bfolded\b|\bclosed\b|\bcompact\b|\bstandard size\b|\bnot extended\b"
    r"|сложенн\w*|в сложенном\b|в собранном виде|нераздвинут\w*"
    r"|დაკეცილ\w*|დაკეცილ\s+მდგომარეობაში)"
)

ExtendedKind = Literal["extended", "standard", "none"]


@dataclass(frozen=True)
class ExtendedCheck:
    kind: ExtendedKind
    word: str | None = None

    @property
    def warning(self) -> bool:
        return self.kind == "extended"


def extended_words(text: str) -> tuple[list[str], list[str]]:
    """(extended words, standard words) in the text; a standard phrase masks an extended word inside it."""
    standard = [(m.start(), m.end(), m.group()) for m in STANDARD.finditer(text)]
    extended = [m.group() for m in EXTENDED.finditer(text) if not any(s <= m.start() < e for s, e, _ in standard)]
    return extended, [w for _, _, w in standard]


def _nearest_word_before_value(quote: str, value_mm: float) -> tuple[ExtendedKind, str] | None:
    """In a quote with both kinds ("closed 120 cm, extended 160 cm"): the kind of word nearest before the value."""
    positions = [m.start() for m in _NUMBER.finditer(quote) if stated_in(value_mm, numbers_in(m.group()))]
    if not positions:
        return None
    words = [(m.start(), "extended", m.group()) for m in EXTENDED.finditer(quote)]
    words += [(m.start(), "standard", m.group()) for m in STANDARD.finditer(quote)]
    before = [w for w in words if w[0] < positions[0]]
    if not before:
        return None
    _, kind, word = max(before)
    return kind, word  # type: ignore[return-value]


def extended_check(candidate: Mapping[str, object]) -> ExtendedCheck:
    """Extended-size words in the candidate's own label and quote (not the page around them, where
    an extendable table mentions its extended size everywhere). When the quote has both kinds, the
    word nearest before the candidate's own number decides; otherwise standard wins."""
    label, quote = str(candidate.get("field", "")), str(candidate.get("evidence", ""))
    extended, standard = extended_words(f"{label} {quote}")
    if extended and standard and isinstance(value := candidate.get("value_mm"), (int, float)):
        if (nearest := _nearest_word_before_value(quote, float(value))) is not None:
            return ExtendedCheck(*nearest)
    if standard:
        return ExtendedCheck("standard", standard[0])
    if extended:
        return ExtendedCheck("extended", extended[0])
    return ExtendedCheck("none")


def is_extended(candidate: Mapping[str, object]) -> bool:
    return extended_check(candidate).kind == "extended"


# --- sources agreeing and disagreeing -----------------------------------------------------------------


def site_url(candidate: Mapping[str, object]) -> str:
    """Where a value comes from as a site: the page a drawing is on, else the source itself."""
    return str(candidate.get("page_url") or candidate.get("source_url") or "")


def usable(candidate: Mapping[str, object]) -> bool:
    """A candidate that can speak for the product's size: not rejected, not packed, not an uncertain match."""
    return not candidate.get("rejected") and not candidate.get("packed") and candidate.get("match") != "uncertain"


@dataclass(frozen=True)
class SourceSize:
    """One source's size, side by side: horizontal sides longer first, so naming doesn't matter."""

    url: str
    height: float | None = None
    diameter: float | None = None
    sides: tuple[float, ...] = ()

    def named(self) -> dict[str, float]:
        out = {name: v for name, v in zip(("longer side", "shorter side"), self.sides)}
        if self.diameter is not None:
            out["diameter"] = self.diameter
        if self.height is not None:
            out["height"] = self.height
        return out


def source_sizes(candidates: Sequence[Candidate]) -> list[SourceSize]:
    """Each source's size from its usable candidates (its chosen value per axis first)."""
    by_source: dict[str, list[Candidate]] = {}
    for c in candidates:
        if usable(c):
            by_source.setdefault(same_page_key(c["source_url"]), []).append(c)
    sizes = []
    for group in by_source.values():
        values: dict[str, float] = {}
        for c in sorted(group, key=lambda c: not c.get("chosen")):
            values.setdefault(c["axis"], c["value_mm"])
        sides = tuple(sorted((values[a] for a in HORIZONTAL if a in values), reverse=True)[:2])
        # A drawing counts as its page's site: the store's own drawing doesn't corroborate the store's text.
        sizes.append(SourceSize(site_url(group[0]), values.get("height"), values.get("diameter"), sides))
    return sizes


def agree(a: float, b: float, within: float = AGREE_WITHIN) -> bool:
    return abs(a - b) <= within * max(a, b)


@dataclass(frozen=True)
class Conflict:
    side: str  # height, diameter, longer side, shorter side
    values: tuple[tuple[float, str], ...]  # (mm, source URL)

    def describe(self) -> str:
        listed = " vs ".join(f"{v:g} mm ({domain_of(url)})" for v, url in self.values)
        return f"sources disagree on the {self.side}: {listed}"


def conflicts(candidates: Sequence[Candidate]) -> list[Conflict]:
    """Sides on which two sources differ by more than 2%."""
    named: dict[str, list[tuple[float, str]]] = {}
    for size in source_sizes(candidates):
        for side, value in size.named().items():
            named.setdefault(side, []).append((value, size.url))
    out = []
    for side, values in named.items():
        if len(values) > 1 and not agree(min(v for v, _ in values), max(v for v, _ in values)):
            out.append(Conflict(side, tuple(values)))
    return out


def corroborated(dims: Mapping[str, object], chosen_url: str, candidates: Sequence[Candidate]) -> bool:
    """Plan 3.5's +0.10: another source on a different site gives every side of the Fit Box within 2%."""
    own = SourceSize("", _float(dims.get("height_mm")), _float(dims.get("diameter_mm")),
                     tuple(sorted((v for k in ("length_mm", "width_mm") if (v := _float(dims.get(k))) is not None), reverse=True)))
    wanted = own.named()
    others = [s for s in source_sizes(candidates) if domain_of(s.url) != domain_of(chosen_url)]
    return bool(wanted) and any(
        all(side in s.named() and agree(value, s.named()[side]) for side, value in wanted.items()) for s in others
    )


def _float(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


# --- the same product -------------------------------------------------------------------------------

# Sizes in names aren't model numbers: "120x60cm", "21 5/8x21", "Ø65", "2.6L".
_SIZE_TOKEN = re.compile(rf"^[ø⌀]?[\d/.,x×х*]+(?:{UNITS_PATTERN}|l|л|ლ)?$", re.IGNORECASE)


def norm_id(text: str) -> str:
    """'RB34C7B4E22/WT' → 'rb34c7b4e22wt'; '801.042.68' → '80104268'."""
    return re.sub(r"[\W_]+", "", text.casefold())


def _model_like(token: str) -> bool:
    """A name token that looks like a model number: letters and digits ('ETD2'), or a long number."""
    core = token.strip("()[],.;:")
    if core.isdigit():
        return len(core) >= 6  # "287674008"; short numbers are sizes or counts
    if _SIZE_TOKEN.match(core) or len(norm_id(core)) < 4:
        return False
    return any(c.isdigit() for c in core) and any(c.isalpha() for c in core)


def identifiers(identity: Mapping[str, str], name: str | None = None) -> list[str]:
    """The product's model number, MPN and GTIN (normalised), plus model-like tokens of its name.

    The store's SKU is left out: it's internal to the store. 'RB34C7B4E22/WT'
    also gives its base 'RB34C7B4E22' (the suffix is often a colour or region code).
    """
    raw = [identity[k] for k in ("model", "mpn", "gtin") if identity.get(k)]
    raw += [t for t in (name or "").split() if _model_like(t)]
    ids: list[str] = []
    for value in raw:
        for variant in (value, value.split("/")[0]):
            if len(n := norm_id(variant)) >= 4 and n not in ids:
                ids.append(n)
    return ids


IdentifierCheck = Literal["match", "missing", "unknown"]


def identifier_check(ids: Sequence[str], url: str, quote: str, text: str | None) -> IdentifierCheck:
    """match: the URL, quote or source text names an identifier; missing: the text is known and doesn't;
    unknown: no identifiers to compare, or no source text (only the judge can tell)."""
    if not ids:
        return "unknown"
    haystack = norm_id(f"{url} {quote} {text or ''}")
    if any(i in haystack for i in ids):
        return "match"
    return "missing" if text else "unknown"


def is_external(candidate: Mapping[str, object], store_url: str) -> bool:
    """A research source (or a drawing on a page) on another site than the store's."""
    return candidate.get("method") in ("research", "diagram") and domain_of(site_url(candidate)) != domain_of(store_url)


def unit_assumed(candidate: Mapping[str, object], text: str | None) -> bool:
    """A drawing's size whose quote and printed text name no unit: the reader assumed one."""
    if candidate.get("method") != "diagram":
        return False
    return not quote_units(str(candidate.get("evidence", ""))) and not quote_units(text or "")


# --- category norms ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CategoryNorm:
    """A row of category_norms (sql/schema.sql). Sides are named length (the longer horizontal side),
    width (the shorter), height and diameter; aspect_rules map "a/b" to [min, max] of side a over side b.
    `shape` is the usual Fit Box; the other shape is accepted too when the ranges name its sides
    (a box-shaped table with a diameter range accepts round tables)."""

    id: str
    name: str
    shape: str
    min_mm: Mapping[str, float]
    max_mm: Mapping[str, float]
    aspect_rules: Mapping[str, Sequence[float]] = field(default_factory=dict)
    description: str = ""

    def accepts(self, shape: str) -> bool:
        side = {"box": "length", "cylinder": "diameter"}.get(shape)
        return shape == self.shape or (side is not None and (side in self.min_mm or side in self.max_mm))


def norm_sides(dims: Mapping[str, object]) -> dict[str, float]:
    sides = sorted((v for k in ("length_mm", "width_mm") if (v := _float(dims.get(k))) is not None), reverse=True)
    out = dict(zip(("length", "width"), sides))
    for key in ("height", "diameter"):
        if (v := _float(dims.get(f"{key}_mm"))) is not None:
            out[key] = v
    return out


def norms_check(dims: Mapping[str, object], norm: CategoryNorm | None) -> list[str] | None:
    """What's outside the category's norms (empty: all plausible); None when there are no norms to check."""
    if norm is None:
        return None
    sides, problems, a_name = norm_sides(dims), [], with_article(norm.name)
    shape = dims.get("shape")
    if isinstance(shape, str) and not norm.accepts(shape):
        problems.append(f"{a_name} is usually a {norm.shape}, not a {shape}")
    for side, value in sides.items():
        low, high = norm.min_mm.get(side), norm.max_mm.get(side)
        if low is not None and value < low:
            problems.append(f"{side} {value:g} mm is below the usual {low:g} mm for {a_name}")
        if high is not None and value > high:
            problems.append(f"{side} {value:g} mm is above the usual {high:g} mm for {a_name}")
    for ratio, bounds in norm.aspect_rules.items():
        a, _, b = ratio.partition("/")
        if a in sides and b in sides and sides[b] and len(bounds) == 2:
            value = sides[a] / sides[b]
            if not bounds[0] <= value <= bounds[1]:
                problems.append(f"{a}/{b} ratio {value:.2f} is outside {bounds[0]:g}–{bounds[1]:g} for {a_name}")
    return problems


def with_article(name: str) -> str:
    """'a sofa', 'an inflatable pool', 'a TV' (by the first letter; good enough for category names)."""
    return f"{'an' if name[:1].lower() in 'aeiou' else 'a'} {name}"
