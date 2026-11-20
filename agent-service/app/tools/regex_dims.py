"""Dimensions in page text, in English, Georgian and Russian (plan section 3.2).

Deterministic. Two kinds of match, each returned with its text as evidence:

- groups: "120 x 60 x 75 cm", "440*430*850 მმ", "W120 x D60 x H75 cm",
  "Ø30 x 20 cm", "120-150 x 60 cm" (a range);
- labelled values: "Width: 120 cm", "W 120 cm", "Ø 305 cm", "სიგრძე 120 სმ",
  "Длина 120 см", "Высота (см): 75", "75 cm high". Neighbouring values with
  different axes merge into one match: "W 120 cm, D 60 cm, H 75 cm".

A lone "120 cm" is ignored: it says nothing about which side it is. A label
with another word in front of or after it ("Seat height", "Высота сиденья",
"სავარძლის სიმაღლე") describes a part, not the product, and is skipped.

Axes come from labels, from an order hint next to a group ("WxDxH", "Ш×Г×В",
"სიგანეxსიღრმეxსიმაღლე"), or, for an unlabelled triple, the usual store
order width × depth × height (marked as assumed). An unlabelled pair keeps its
axes unknown. Each match records the nearest size word: packed ("package",
"box", "shipping", "შეფუთვა", "упаковка", "в упаковке") or assembled
("assembled", "без упаковки", "შეფუთვის გარეშე").
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.tools.dimensions import LETTER_CLASS, NUMBER_PATTERN, UNITS_PATTERN, parse_number, to_mm
from app.tools.jsonld import Axis, Dimension, Method

SizeKind = Literal["packed", "assembled"]
Order = Literal["labels", "hint", "assumed", "unknown"]

MAX_MM = 100_000  # 100 m: anything longer is not a product size
BEFORE_CHARS = 80  # how far back on the line to look for size words and order hints
AFTER_CHARS = 15  # "120 x 60 cm (packed)"
HEADING_CHARS = 60  # a line above counts as a heading ("Package dimensions") up to this length

L = LETTER_CLASS
NUM = NUMBER_PATTERN
# Inch fractions: "21 5/8", "21 ¾".
FRACTIONS = {"¼": 0.25, "½": 0.5, "¾": 0.75, "⅛": 0.125, "⅜": 0.375, "⅝": 0.625, "⅞": 0.875}
_FRACTION_CHARS = "".join(FRACTIONS)
QTY = rf"{NUM}(?:\s+\d{{1,2}}/\d{{1,2}}|\s*[{_FRACTION_CHARS}])?"
_QUANTITY = re.compile(rf"(?P<n>{NUM})(?:\s+(?P<fn>\d{{1,2}})/(?P<fd>\d{{1,2}})|\s*(?P<fc>[{_FRACTION_CHARS}]))?")
_ENGLISH_LABEL = r"width|height|depth|length|diameter|diam\.?|dia\.?"
_STEM_LABEL = rf"(?:ширин|высот|глубин|длин|диаметр|სიგან|სიმაღლ|სიღრმ|სიგრძ|დიამეტრ)[{L}]*"
# A unit ends at a non-letter, or at a glued "x"/"х" before the next value ("90 смхШирина 90 см").
_GLUED_SEP = rf"[xXхХ]\s*(?:\d|[WDHLШГВДØ⌀∅]|(?i:{_ENGLISH_LABEL}|{_STEM_LABEL}))"
UNIT = rf"(?i:{UNITS_PATTERN})(?:(?![{L}²³\d])|(?={_GLUED_SEP}))"
SEP = r"\s*(?:[xX×хХ*✕✖]|(?i:by(?![{L}])))\s*".replace("{L}", L)
RANGE = rf"\s*(?:[-–—]|(?i:to|до)(?![{L}]))\s*"

# Inline labels inside a group: "W120 x D60 x H75", "Ø30 x 20", "Ш60×Г40×В170".
INLINE_AXES: dict[str, Axis] = {
    "W": "width", "D": "depth", "H": "height", "L": "length",
    "Ш": "width", "Г": "depth", "В": "height", "Д": "length",
    "Ø": "diameter", "⌀": "diameter", "∅": "diameter",
}
INLINE = rf"(?:[WDHLШГВД](?![{L}])|[Ø⌀∅])"

# Order hints next to a group, lowercased.
HINT_AXES: dict[str, Axis] = {
    "w": "width", "width": "width", "d": "depth", "depth": "depth",
    "h": "height", "height": "height", "l": "length", "length": "length",
    "ш": "width", "ширина": "width", "г": "depth", "глубина": "depth",
    "в": "height", "высота": "height", "д": "length", "длина": "length",
    "სიგანე": "width", "სიღრმე": "depth", "სიმაღლე": "height", "სიგრძე": "length",
}
_HINT_SEP = r"\s*[xX×хХ*/]\s*"
_HINT_TOKEN = "|".join(sorted(map(re.escape, HINT_AXES), key=len, reverse=True))

# Labels before a value: English words, Russian and Georgian stems (any ending),
# single letters (Cyrillic ones need a colon: "в 75 см" is the preposition "in").
WORD_LABELS: tuple[tuple[str, Axis], ...] = (
    ("width", "width"), ("height", "height"), ("depth", "depth"), ("length", "length"),
    ("diameter", "diameter"), ("diam", "diameter"), ("dia", "diameter"),
    ("ширин", "width"), ("высот", "height"), ("глубин", "depth"), ("длин", "length"), ("диаметр", "diameter"),
    ("სიგან", "width"), ("სიმაღლ", "height"), ("სიღრმ", "depth"), ("სიგრძ", "length"), ("დიამეტრ", "diameter"),
)
LABEL = (
    rf"(?P<label>(?i:{_ENGLISH_LABEL}|{_STEM_LABEL})(?![{L}])"
    rf"|[WDHLШГВД](?![{L}])|[Ø⌀∅])"
)
CYRILLIC_LETTERS = frozenset("ШГВД")
POSTFIX_AXES: dict[str, Axis] = {
    "wide": "width", "high": "height", "tall": "height", "deep": "depth", "long": "length",
    "in diameter": "diameter",
}

# Size words. An assembled phrase masks the packed word inside it ("без упаковки").
PACKED = re.compile(
    r"(?i:packag\w*|packing|packed|\bbox(?:ed|es)?\b|carton\w*|shipping|shipment|parcel|unassembled|disassembled"
    r"|упаков\w*|коробк\w*|транспортн\w*|разобранн\w*|შეფუთ\w*|ყუთ\w*|ტრანსპორტირ\w*|ასაწყობ\w*)"
)
# Flat-pack sizes count as packed: "Size unassembled" (JYSK), "ზომა ასაწყობი", "в разобранном виде".
ASSEMBLED = re.compile(
    r"(?i:(?<![a-z])assembled|unpacked|without (?:the )?(?:packaging|package|box)|out of (?:the )?box"
    r"|без упаковки|в собранном виде|собранн\w*|შეფუთვის გარეშე|აწყობილ\w*)"
)

# Words allowed around a label: "Overall width", "Высота в упаковке", "საერთო სიმაღლე".
QUALIFIERS = frozenset({
    "overall", "total", "max", "maximum", "min", "minimum", "approx", "approximately", "ca", "about",
    "product", "item", "outer", "outside", "external", "exterior", "net", "actual", "size", "sizes",
    "dimension", "dimensions", "measurements", "the", "in", "with", "packaged", "assembled", "adjustable", "from",
    "общая", "общий", "общие", "максимальная", "максимальный", "макс", "габаритная", "габаритный",
    "габаритные", "габариты", "внешняя", "внешний", "наружная", "наружный", "размер", "размеры",
    "товара", "изделия", "в", "виде", "собранном", "без", "примерно", "около", "от", "до", "регулируемая",
    "საერთო", "მაქსიმალური", "მაქს", "გარე", "ზომა", "ზომები", "პროდუქტის", "ნივთის", "გარეშე",
    "დაახლოებით", "რეგულირებადი", "განზომილებები", "measurement",
})
_SEGMENT_BREAKS = "\n,;|•·:()[]/."
_TITLE_BREAKS = "\n,;|•·()[]"
SEPARATOR_WORDS = frozenset({"x", "х", "by"})  # allowed before a label, but not where its phrase starts
# "Width: 59.06" (150.0 cm)": the conversion in brackets belongs to the value.
CONVERSION = rf"(?:\s*\(\s*(?P<ca>{QTY})\s*(?P<cu>{UNIT})\s*\))?"
METRIC_UNITS = frozenset({"mm", "cm", "m", "мм", "см", "м", "მმ", "სმ", "მ"})
# "Dimensions (cm): Height: 41.5 x Width: 41": the unit in the row title.
ROW_UNIT = re.compile(rf"(?:\(\s*(?P<p>{UNIT})\s*\)|,\s*(?P<c>{UNIT}))\s*:")


def _group_value(i: int) -> str:
    """One value of a group: optional inline label, number or range, optional unit, optional trailing label."""
    return (
        rf"(?:(?P<l{i}>{INLINE})\s*[:=]?\s*)?"
        rf"(?P<a{i}>{QTY})(?:{RANGE}(?P<b{i}>{QTY}))?(?:\s*(?P<u{i}>{UNIT}))?"
        rf"(?:\s*(?P<t{i}>[WDHL])(?![{L}]))?"  # "16” W x 13” L x 7” H"
    )


GROUP = re.compile(
    rf"(?<![\w.,]){_group_value(1)}{SEP}{_group_value(2)}(?:{SEP}{_group_value(3)})?"
    rf"(?!{SEP}(?:{INLINE}\s*)?\d)"
)
LABELLED = re.compile(
    rf"(?:(?<![{L}\d])|(?<=[мМmM\"][xXхХ])){LABEL}(?P<post>[^\d\n]{{0,30}}?)"
    rf"(?P<a>{QTY})(?:{RANGE}(?P<b>{QTY}))?(?:\s*(?P<u>{UNIT}){CONVERSION})?"
)
POSTFIX = re.compile(
    rf"(?<![\w.,])(?P<a>{QTY})(?:{RANGE}(?P<b>{QTY}))?\s*(?P<u>{UNIT})\s+"
    rf"(?P<word>(?i:wide|high|tall|deep|long|in diameter))(?![{L}])"
)
HINT = re.compile(rf"(?<![{L}])(?i:(?:{_HINT_TOKEN})(?:{_HINT_SEP}(?:{_HINT_TOKEN})){{1,2}})(?![{L}])")
# "Dimensions (cm):", "Размеры, см:", "Dimensions in cm:" → the unit for bare numbers after it.
LABEL_UNIT = re.compile(
    rf"(?:\(\s*(?P<p>{UNIT})\s*\)|,\s*(?P<c>{UNIT})\s*\)?|(?<![{L}])(?i:in|в)\s+(?P<w>{UNIT}))\s*[:=]?\s*$"
)
_PRECEDING_GROUP_PART = re.compile(rf"\d\s*(?:{UNIT})?{SEP}$")
_SIMPLE_GAP = re.compile(r"^(?:[\s,;|/·•.\-–—xXхХ×*]+|(?i:\band\b|\bи\b|და))*$")
_LENGTH = re.compile(rf"{QTY}\s*{UNIT}")


@dataclass(frozen=True)
class Value:
    axis: Axis | None
    min_mm: float
    max_mm: float

    @property
    def is_range(self) -> bool:
        return self.min_mm != self.max_mm


@dataclass(frozen=True)
class TextMatch:
    values: tuple[Value, ...]
    evidence: str  # the matched text
    start: int
    end: int
    order: Order  # where the axes came from
    size_kind: SizeKind | None = None
    size_word: str | None = None  # the size word that decided size_kind

    @property
    def packed(self) -> bool:
        return self.size_kind == "packed"

    @property
    def axes_known(self) -> bool:
        return all(v.axis for v in self.values)

    def by_axis(self) -> dict[Axis, Value]:
        return {v.axis: v for v in self.values if v.axis}


# --- small helpers -------------------------------------------------------------


def parse_quantity(text: str) -> float | None:
    """'120' → 120; '42,5' → 42.5; '21 5/8' → 21.625; '21 ¾' → 21.75."""
    match = _QUANTITY.fullmatch(text.strip())
    whole = parse_number(match["n"]) if match else None
    if match is None or whole is None:
        return None
    if match["fn"]:
        denominator = int(match["fd"])
        return whole + int(match["fn"]) / denominator if denominator else None
    return whole + FRACTIONS[match["fc"]] if match["fc"] else whole


def _mm(number: str | None, unit: str) -> float | None:
    value = parse_quantity(number) if number else None
    mm = to_mm(value, unit) if value is not None else None
    return mm if mm is not None and 0 < mm <= MAX_MM else None


def _value(axis: Axis | None, a: str, b: str | None, unit: str) -> Value | None:
    low, high = _mm(a, unit), _mm(b, unit) if b else None
    if low is None or (b and high is None):
        return None
    high = high if high is not None else low
    return Value(axis, min(low, high), max(low, high))


def _line_start(text: str, pos: int) -> int:
    return text.rfind("\n", 0, pos) + 1


def _label_unit(label: str) -> str | None:
    """'Dimensions (cm): ' → 'cm'; 'Размеры, см:' → 'см'; 'Size in mm' → 'mm'."""
    match = LABEL_UNIT.search(label.rstrip())
    return next((g for g in match.groups() if g), None) if match else None


def _words(text: str) -> list[str]:
    return [w.lower() for w in re.findall(rf"[{L}]+", text)]


def _allowed_word(word: str) -> bool:
    return (
        word in QUALIFIERS
        or bool(PACKED.fullmatch(word) or ASSEMBLED.fullmatch(word))
        or bool(re.fullmatch(UNIT, word))
    )


def label_axis(label: str) -> Axis | None:
    if label in INLINE_AXES:
        return INLINE_AXES[label]
    lowered = label.lower().rstrip(".")
    return next((axis for stem, axis in WORD_LABELS if lowered.startswith(stem)), None)


# --- size words and order hints --------------------------------------------------


def _heading_above(text: str, line_start: int) -> int | None:
    """Where the previous line starts, if it is a short heading ("Package dimensions"), not a spec row."""
    if line_start == 0:
        return None
    previous_start = _line_start(text, line_start - 1)
    previous = text[previous_start:line_start - 1]
    return previous_start if len(previous) <= HEADING_CHARS and not re.search(r"\d", previous) else None


def context_before(text: str, start: int) -> str:
    """The line before `start` (up to BEFORE_CHARS); with nothing but a bullet there, the heading above too.

    'ზომები (სიმაღლე x სიგანე x სიღრმე):' on its own line names the axes of the numbers below it.
    """
    line_start = _line_start(text, start)
    before = text[max(line_start, start - BEFORE_CHARS):start]
    if not re.search(rf"[{L}]", before) and (heading := _heading_above(text, line_start)) is not None:
        return text[heading:line_start - 1] + " " + before.strip()
    return before


def size_kind(text: str, start: int, end: int) -> tuple[SizeKind | None, str | None]:
    """The nearest packed or assembled word around text[start:end]: on its line, or in a heading above it."""
    line_start = _line_start(text, start)
    before = max(line_start, start - BEFORE_CHARS)
    if not re.search(rf"[{L}]", text[before:start]) and (heading := _heading_above(text, line_start)) is not None:
        before = heading
    after = re.split(r"[.;\n]", text[end:end + AFTER_CHARS], maxsplit=1)[0]
    window = text[before:end + len(after)]

    def distance(s: int, e: int) -> int:
        s, e = s + before, e + before
        return max(0, start - e, s - end)

    assembled = [(m.start(), m.end()) for m in ASSEMBLED.finditer(window)]
    hits: list[tuple[int, SizeKind, str]] = [(distance(s, e), "assembled", window[s:e]) for s, e in assembled]
    hits += [
        (distance(m.start(), m.end()), "packed", m.group())
        for m in PACKED.finditer(window)
        if not any(s <= m.start() < e for s, e in assembled)
    ]
    if not hits:
        return None, None
    _, kind, word = min(hits, key=lambda h: h[0])
    return kind, word


def order_hint(text: str, start: int, end: int, count: int) -> tuple[Axis, ...] | None:
    """Axes from 'WxDxH', 'Ш×Г×В' or 'სიგანეxსიღრმეxსიმაღლე' before (or in a heading above) or just after."""
    before = context_before(text, start)
    after = text[end:end + 40].split("\n", 1)[0]
    candidates = [*reversed(HINT.findall(before)), *HINT.findall(after)]
    for hint in candidates:
        tokens = [t.lower() for t in re.split(_HINT_SEP, hint)]
        axes = tuple(HINT_AXES[t] for t in tokens)
        if len(axes) == count and len(set(axes)) == count:
            return axes
    return None


# --- groups: "120 x 60 x 75 cm" ------------------------------------------------------


def _group_axes(text: str, m: re.Match[str], count: int) -> tuple[tuple[Axis | None, ...], Order]:
    labels = [m[f"l{i}"] or m[f"t{i}"] for i in range(1, count + 1)]
    if any(labels):
        axes = [INLINE_AXES[l] if l else None for l in labels]
        if count == 2 and axes.count("diameter") == 1 and None in axes:
            axes = [a or "height" for a in axes]  # "Ø30 x 20 cm": diameter × height
        return tuple(axes), "labels" if all(axes) else "unknown"
    if hint := order_hint(text, m.start(), m.end(), count):
        return hint, "hint"
    if count == 3:
        return ("width", "depth", "height"), "assumed"
    return (None,) * count, "unknown"


def _group(text: str, m: re.Match[str]) -> TextMatch | None:
    if _PRECEDING_GROUP_PART.search(text[max(0, m.start() - 20):m.start()]):
        return None  # the tail of a longer chain ("1 x 2 x 3 x 4 cm")
    count = 3 if m["a3"] else 2
    units = [m[f"u{i}"] for i in range(1, count + 1)]
    fallback = _label_unit(context_before(text, m.start()))
    axes, order = _group_axes(text, m, count)
    values = []
    for i in range(count):
        unit = units[i] or next((u for u in units[i + 1:] if u), None) or fallback
        value = _value(axes[i], m[f"a{i + 1}"], m[f"b{i + 1}"], unit) if unit else None
        if value is None:
            return None
        values.append(value)
    kind, word = size_kind(text, m.start(), m.end())
    return TextMatch(tuple(values), m.group(), m.start(), m.end(), order, kind, word)


# --- labelled values: "Width: 120 cm" ------------------------------------------------


def _prefix_start(text: str, label_start: int) -> int | None:
    """Where the label's phrase starts ("Overall width" → at "Overall"); None for "Seat height".

    Only qualifiers may sit between the label and the previous break.
    """
    if label_start >= 2 and text[label_start - 1] in "xXхХ" and text[label_start - 2] in "мМmM\"":
        # Glued to the previous value ("90 смхШирина"): the row's title decides for the whole chain.
        colon = text.rfind(":", _line_start(text, label_start), label_start)
        return label_start if _row_title_ok(text, colon) else None
    window_start = max(0, label_start - 40)
    window = text[window_start:label_start]
    segment_start = window_start + max(window.rfind(ch) for ch in _SEGMENT_BREAKS) + 1
    segment = text[segment_start:label_start]
    if not all(w in SEPARATOR_WORDS or _allowed_word(w) for w in _words(segment)):
        return None
    if not segment.strip() and not _row_title_ok(text, segment_start - 1):
        return None
    # The phrase starts at the first qualifier ("Overall width"), not at a separator ("41.5 x Width").
    first = next((w for w in re.finditer(rf"[{L}]+", segment) if w.group().lower() not in SEPARATOR_WORDS), None)
    return segment_start + first.start() if first else label_start


def _row_title_ok(text: str, colon: int) -> bool:
    """A row title right before the label: 'Размеры: Длина' yes, 'Спальное место: Длина' (a part) no."""
    if colon < 0 or text[colon] != ":":
        return True
    window = text[max(0, colon - 40):colon]
    title = window[max(window.rfind(ch) for ch in _TITLE_BREAKS) + 1:]
    return all(_allowed_word(w) for w in _words(title))


def _row_unit(text: str, label_start: int) -> str | None:
    """The unit a row title on the same line gives: 'Dimensions (cm): Height: 41.5' → 'cm'."""
    matches = list(ROW_UNIT.finditer(text, _line_start(text, label_start), label_start))
    return next((g for g in matches[-1].groups() if g), None) if matches else None


def _labelled(text: str, m: re.Match[str]) -> TextMatch | None:
    label, post = m["label"], m["post"]
    if label in CYRILLIC_LETTERS and not re.search(r"[:=]", post):
        return None
    start = _prefix_start(text, m.start())
    if start is None or not all(_allowed_word(w) for w in _words(post)):
        return None
    unit = m["u"] or _label_unit(post.rstrip(" :=-–—")) or _row_unit(text, m.start())
    if m["cu"] and m["cu"].lower() in METRIC_UNITS and not m["b"]:
        value = _value(label_axis(label), m["ca"], None, m["cu"])  # '59.06" (150.0 cm)': the exact metric figure
    else:
        value = _value(label_axis(label), m["a"], m["b"], unit) if unit else None
    if value is None or value.axis is None:
        return None
    kind, word = size_kind(text, start, m.end())
    return TextMatch((value,), text[start:m.end()], start, m.end(), "labels", kind, word)


def _postfix(text: str, m: re.Match[str]) -> TextMatch | None:
    value = _value(POSTFIX_AXES[m["word"].lower()], m["a"], m["b"], m["u"])
    if value is None:
        return None
    kind, word = size_kind(text, m.start(), m.end())
    return TextMatch((value,), m.group(), m.start(), m.end(), "labels", kind, word)


def _gap_joins(gap: str) -> bool:
    """Separators only, or up to three short lines with no other length in them ("Weight: 20 kg")."""
    if _SIMPLE_GAP.match(gap):
        return True
    lines = gap.strip("\n ").split("\n")
    return "\n" in gap and len(lines) <= 3 and len(gap) <= 160 and not _LENGTH.search(gap)


def _merge(text: str, singles: list[TextMatch]) -> list[TextMatch]:
    """'W 120 cm, D 60 cm, H 75 cm' → one match with three axes."""
    merged: list[TextMatch] = []
    for single in singles:
        last = merged[-1] if merged else None
        if (
            last is not None
            and single.values[0].axis not in last.by_axis()
            # A row under a "Package dimensions" heading only sees the heading from the first row.
            and single.size_kind in (last.size_kind, None)
            and _gap_joins(text[last.end:single.start])
        ):
            merged[-1] = TextMatch(
                last.values + single.values, text[last.start:single.end], last.start, single.end,
                "labels", last.size_kind, last.size_word,
            )
        else:
            merged.append(single)
    return merged


# --- main entry point --------------------------------------------------------------


def _overlaps(match: TextMatch, taken: list[TextMatch]) -> bool:
    return any(match.start < t.end and t.start < match.end for t in taken)


def _dedupe(matches: list[TextMatch]) -> list[TextMatch]:
    seen: set[tuple[object, ...]] = set()
    unique = []
    for match in matches:
        key = (match.values, match.size_kind)
        if key not in seen:
            seen.add(key)
            unique.append(match)
    return unique


def _scan(
    pattern: re.Pattern[str], text: str, accept: Callable[[str, re.Match[str]], TextMatch | None]
) -> list[TextMatch]:
    """Like finditer, but a rejected match doesn't hide the ones inside it.

    In "В разложенном виде: Длина 220 см" the letter "В" matches first and is
    rejected; the search then resumes right after it and finds "Длина 220 см".
    """
    found: list[TextMatch] = []
    pos = 0
    while (m := pattern.search(text, pos)) is not None:
        if (match := accept(text, m)) is not None:
            found.append(match)
            pos = m.end()
        else:
            pos = m.start() + 1
    return found


def find_dimensions(text: str) -> list[TextMatch]:
    """Every dimension match in the text, in reading order, without repeats."""
    groups = [g for m in GROUP.finditer(text) if (g := _group(text, m))]
    singles: list[TextMatch] = []
    found = _scan(LABELLED, text, _labelled) + _scan(POSTFIX, text, _postfix)
    for single in sorted(found, key=lambda s: s.start):
        if not _overlaps(single, groups) and not _overlaps(single, singles):
            singles.append(single)
    matches = groups + _merge(text, singles)
    return _dedupe(sorted(matches, key=lambda m: m.start))


def to_dimensions(match: TextMatch, method: Method = "regex", where: str = "page text") -> list[Dimension]:
    """A match's labelled values as Dimensions (values with unknown axes are left out)."""
    note = {"hint": " (axis order from the page)", "assumed": " (read as width × depth × height)"}.get(match.order, "")
    return [
        Dimension(
            axis=v.axis,
            value_mm=v.max_mm,
            syntax=method,
            field=f"{where}{note}",
            raw=match.evidence,
            packed=match.packed,
            min_mm=v.min_mm if v.is_range else None,
        )
        for v in match.values
        if v.axis
    ]
