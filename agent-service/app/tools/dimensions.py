"""Length values and units → millimetres (English, Russian, Georgian)."""

import re

MM_PER_UNIT: dict[str, float] = {
    "mm": 1, "millimeter": 1, "millimeters": 1, "millimetre": 1, "millimetres": 1,
    "cm": 10, "centimeter": 10, "centimeters": 10, "centimetre": 10, "centimetres": 10,
    "dm": 100,
    "m": 1000, "meter": 1000, "meters": 1000, "metre": 1000, "metres": 1000,
    "in": 25.4, "inch": 25.4, "inches": 25.4, '"': 25.4, "″": 25.4, "”": 25.4,
    "ft": 304.8, "foot": 304.8, "feet": 304.8, "'": 304.8, "′": 304.8,
    # Russian
    "мм": 1, "см": 10, "дм": 100, "м": 1000,
    "миллиметр": 1, "миллиметров": 1, "миллиметра": 1,
    "сантиметр": 10, "сантиметров": 10, "сантиметра": 10,
    "метр": 1000, "метров": 1000, "метра": 1000,
    # Georgian
    "მმ": 1, "სმ": 10, "მ": 1000,
    "მილიმეტრი": 1, "სანტიმეტრი": 10, "მეტრი": 1000,
}

# UN/CEFACT codes used by schema.org QuantitativeValue.unitCode
UNIT_CODES: dict[str, str] = {"MMT": "mm", "CMT": "cm", "DMT": "dm", "MTR": "m", "INH": "in", "FOT": "ft"}

_NUMBER = r"\d+(?:[   ,]\d{3})*(?:[.,]\d+)?"
_UNITS = "|".join(sorted((re.escape(u) for u in MM_PER_UNIT), key=len, reverse=True))
_LETTER = r"A-Za-zА-Яа-яЁёა-ჰ"
_VALUE_WITH_UNIT = re.compile(rf"({_NUMBER})\s*({_UNITS})(?![{_LETTER}])", re.IGNORECASE)
_BARE_NUMBER = re.compile(rf"^\s*({_NUMBER})\s*$")
_ANY_NUMBER = re.compile(_NUMBER)
_UNIT_IN_LABEL = re.compile(rf"(?:^|[\s(,\[/])({_UNITS})(?![{_LETTER}])\s*\)?\s*$", re.IGNORECASE)

# Shared with the regex parser (app/tools/regex_dims.py).
NUMBER_PATTERN = _NUMBER
UNITS_PATTERN = _UNITS
LETTER_CLASS = _LETTER


def _comma_is_thousands(text: str) -> bool:
    """'1,200' and '12,500,000' use thousands commas; '1,2', '12,50' and '0,750' don't."""
    head, *groups = text.split(",")
    return head not in ("", "0") and all(len(g) == 3 and g.isdigit() for g in groups)


def parse_number(text: str) -> float | None:
    """'1 200' → 1200, '1,200' → 1200, '1,2' → 1.2, '0,75' → 0.75, '1.200,5' → 1200.5."""
    cleaned = re.sub(r"[   ]", "", text.strip())
    if "," in cleaned and "." in cleaned:
        decimal = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
        thousands = "." if decimal == "," else ","
        cleaned = cleaned.replace(thousands, "").replace(decimal, ".")
    elif "," in cleaned:
        if _comma_is_thousands(cleaned):
            cleaned = cleaned.replace(",", "")
        elif cleaned.count(",") == 1:
            cleaned = cleaned.replace(",", ".")
        else:
            return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def normalize_unit(unit: str) -> str | None:
    """A unit name, symbol or UN/CEFACT code → a key of MM_PER_UNIT."""
    stripped = unit.strip().rstrip(".")
    if stripped.upper() in UNIT_CODES:
        return UNIT_CODES[stripped.upper()]
    lowered = stripped.lower()
    return lowered if lowered in MM_PER_UNIT else None


def to_mm(value: float, unit: str) -> float | None:
    key = normalize_unit(unit)
    return None if key is None else round(value * MM_PER_UNIT[key], 3)


def parse_length(text: str, default_unit: str | None = None) -> float | None:
    """'120 cm' → 1200.0; '47.2in' → 1198.88; '120' with default_unit 'cm' → 1200.0.

    Returns None when there's no number, the unit is unknown, or there's
    more than one number in the text ("120 x 60 cm" is the regex parser's job).
    """
    if len(_ANY_NUMBER.findall(text)) > 1:
        return None
    matches = _VALUE_WITH_UNIT.findall(text)
    if len(matches) == 1:
        number = parse_number(matches[0][0])
        return None if number is None else to_mm(number, matches[0][1])
    if not matches and default_unit:
        bare = _BARE_NUMBER.match(text)
        number = parse_number(bare.group(1)) if bare else None
        return None if number is None else to_mm(number, default_unit)
    return None


def unit_in_label(label: str) -> str | None:
    """'Ширина, см' → 'см'; 'Width (cm)' → 'cm'; 'Width' → None."""
    match = _UNIT_IN_LABEL.search(label.strip())
    return match.group(1) if match else None
