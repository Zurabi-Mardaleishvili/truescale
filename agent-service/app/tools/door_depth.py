"""Appliance depths: the body depth versus the depth with the door (or a washer's hatch).

Fridges, washing machines and ovens often list two depths: the body alone
("Глубина 45 см") and with the door, hatch or handles ("Глубина с люком
52.5 см"). The Fit Box uses the body depth; the depth with the door is kept
as a note on its evidence. Words are matched only in a value's own label and
quote, never in the page around it ("კარების რაოდენობა", number of doors, is
elsewhere on the page and isn't a depth label).
"""

import re

# English, Russian ("дверь", "дверцей", "люком"), Georgian ("კარით", "კარის", "კარები"; not
# "კარადა", a wardrobe).
DOOR_WORDS = re.compile(
    r"(?i:\bdoors?\b|\bhatch\w*|\bhandles?\b|двер\w*|люк\w*|ручк\w*"
    r"|(?<![ა-ჰ])კარ(?:ი|ით|ის|ებ\w*|ზე)(?![ა-ჰ]))"
)


def with_door(axis: str, label: str, quote: str = "") -> bool:
    """A depth whose own label or quote says it includes the door, hatch or handles."""
    return axis == "depth" and bool(DOOR_WORDS.search(f"{label} {quote}"))


def door_note(value_mm: float) -> str:
    return f"with the door: {round(value_mm, 1):g} mm"
