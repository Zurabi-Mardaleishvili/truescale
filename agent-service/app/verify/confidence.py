"""The computed confidence score (plan section 3.5). Never a model's self-reported confidence.

Base, from the weakest source behind the Fit Box:
    platform data, JSON-LD, microdata, Open Graph      0.90
    page text, regex match                             0.80
    page text, LLM extraction (also the store's own
      page read by the research agent)                 0.70
    manufacturer document or page, identifier match    0.75
    other retailer, identifier match                   0.60
    external source without an identifier, judged the
      same product by the LLM judge (our addition)     0.50
    a size a user confirmed before for the same page
      or model number (plan 4; our addition)           0.95
    the store's own dimension drawing, read by
      Sol vision (our addition)                        0.65
    a dimension drawing on another site whose page or
      drawing names the model (our addition)           0.60
    (a drawing judged the same product: 0.50 as above)
Adjustments:
    two independent sources agree within 2%           +0.10
    a verifier warning (e.g. possible packed size)    −0.30  (once)
    outside category norms                            −0.40
The research agent's own "match" is never scored: it only decides which
candidates may be used at all.

Level: high ≥ 0.85, medium ≥ 0.60, low below (the confirm form shows it).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.verify.rules import IdentifierCheck

Level = Literal["high", "medium", "low"]

STRUCTURED = 0.90
REGEX = 0.80
PAGE_LLM = 0.70
MANUFACTURER_ID = 0.75
RETAILER_ID = 0.60
JUDGED_SAME = 0.50
UNKNOWN_SOURCE = 0.50
CONFIRMED = 0.95
DIAGRAM_STORE = 0.65
DIAGRAM_ID = 0.60
AGREEMENT = 0.10
WARNING = -0.30
OUTSIDE_NORMS = -0.40
HIGH, MEDIUM = 0.85, 0.60

STRUCTURED_METHODS = frozenset({"shopify", "woocommerce", "json-ld", "microdata", "opengraph"})
MANUFACTURER_KINDS = frozenset({"manufacturer_document", "manufacturer_page"})


@dataclass(frozen=True)
class Base:
    value: float
    label: str


def source_base(method: str, external: bool = False, source_kind: str | None = None,
                identifier: IdentifierCheck | Literal["judged_same"] | None = None) -> Base:
    """The base for one candidate's source."""
    if method in STRUCTURED_METHODS:
        return Base(STRUCTURED, "the store's structured data")
    if method == "regex":
        return Base(REGEX, "the page text (regex)")
    if method == "diagram":
        return _diagram_base(external, identifier)
    if method == "llm" or (method == "research" and not external):
        return Base(PAGE_LLM, "the page text read by AI")
    if method == "research" and identifier == "match":
        if source_kind in MANUFACTURER_KINDS:
            return Base(MANUFACTURER_ID, "a manufacturer source naming the model")
        return Base(RETAILER_ID, "another retailer naming the model")
    if method == "research" and identifier == "judged_same":
        return Base(JUDGED_SAME, "an external source judged the same product")
    return Base(UNKNOWN_SOURCE, "an unconfirmed source")


def _diagram_base(external: bool, identifier: IdentifierCheck | Literal["judged_same"] | None) -> Base:
    if not external:
        return Base(DIAGRAM_STORE, "the store's dimension drawing read by AI")
    if identifier == "match":
        return Base(DIAGRAM_ID, "a dimension drawing on a page naming the model")
    if identifier == "judged_same":
        return Base(JUDGED_SAME, "a dimension drawing judged the same product")
    return Base(UNKNOWN_SOURCE, "an unconfirmed drawing")


@dataclass(frozen=True)
class Score:
    value: float
    level: Level
    parts: tuple[tuple[str, float], ...]  # (what, effect), base first

    def explain(self) -> str:
        base, *adjustments = self.parts
        text = f"{base[0]} {base[1]:.2f}"
        for what, effect in adjustments:
            text += f", {what} {effect:+.2f}"
        return text


def level(value: float) -> Level:
    if value >= HIGH:
        return "high"
    return "medium" if value >= MEDIUM else "low"


def score(bases: Sequence[Base], agreed: bool = False, warned: bool = False, outside_norms: bool = False) -> Score:
    """The weakest base, then the adjustments; clamped to 0..1 and rounded to 2 places."""
    weakest = min(bases, key=lambda b: b.value) if bases else Base(UNKNOWN_SOURCE, "an unknown source")
    parts: list[tuple[str, float]] = [(f"base: {weakest.label}", weakest.value)]
    if agreed:
        parts.append(("two independent sources agree", AGREEMENT))
    if warned:
        parts.append(("verifier warning", WARNING))
    if outside_norms:
        parts.append(("outside category norms", OUTSIDE_NORMS))
    value = round(min(1.0, max(0.0, sum(effect for _, effect in parts))), 2)
    return Score(value, level(value), tuple(parts))
