"""Past confirmations (plan section 4, Demo Day version: exact matches, no embeddings; plan 3.8 result caching).

publish stores every confirmed scan in `confirmations`. A new scan reuses the
latest confirmed size when it is for:
- the same canonical URL: looked up in POST /scans before the graph runs, so
  the store isn't even fetched (app/api/runs.py);
- a product with the same identifier: looked up right after parse_structured,
  the first point where the page's identity is known (app/graph/nodes/recall.py).
Either way the scan goes straight to the confirm form with the size filled in,
at high confidence. A rescan ({"rescan": true} on POST /scans) skips both.

Identifiers are the GTIN, MPN and model number, at least 4 characters, compared
without regard to case. Never the SKU: it is a store's own numbering, so one SKU
on two stores can be two different products.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Any, Literal

from app.graph.dims import describe_dims
from app.graph.state import Candidate, Dims
from app.verify.confidence import CONFIRMED, Base, score

Match = Literal["url", "identifier"]

IDENTIFIER_KEYS = ("gtin", "mpn", "model")  # most specific first
MIN_IDENTIFIER = 4
RECALL_METHOD = "confirmation"
AGREE_WITHIN = 0.02  # the page's own size agrees with the confirmed one within 2% per side
# Fit Box fields → evidence axes, as dims.py fills them (width → length_mm, depth → width_mm).
AXIS_FOR_FIELD = {"length_mm": "width", "width_mm": "depth", "height_mm": "height", "diameter_mm": "diameter"}
SHAPE_FIELDS = {"box": ("length_mm", "width_mm", "height_mm"), "cylinder": ("diameter_mm", "height_mm")}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


@dataclass(frozen=True)
class PastConfirmation:
    """A confirmations row (sql/schema.sql)."""

    id: int
    created_at: datetime
    canonical_url: str
    identifier: str | None
    title: str | None
    category_id: str | None
    dims: Dims
    source_method: str
    source_url: str | None


def complete_dims(value: object) -> Dims | None:
    """The row's dims if they make a whole Fit Box (shape and every side, positive); else None."""
    if not isinstance(value, Mapping) or value.get("shape") not in SHAPE_FIELDS:
        return None
    dims: dict[str, Any] = {"shape": value["shape"]}
    for field in SHAPE_FIELDS[value["shape"]]:
        side = value.get(field)
        if isinstance(side, bool) or not isinstance(side, int | float) or side <= 0:
            return None
        dims[field] = float(side)
    return dims  # type: ignore[return-value]


def past_confirmation(row: Mapping[str, Any] | None) -> PastConfirmation | None:
    """A database row as a PastConfirmation; None when there's no row or its dims are unusable."""
    if row is None or (dims := complete_dims(row.get("dims"))) is None:
        return None
    return PastConfirmation(
        id=row["id"], created_at=row["created_at"], canonical_url=row["canonical_url"],
        identifier=row.get("identifier"), title=row.get("title"), category_id=row.get("category_id"),
        dims=dims, source_method=row.get("source_method") or "user", source_url=row.get("source_url"),
    )


def lookup_identifiers(identity: Mapping[str, str]) -> list[str]:
    """The identity's GTIN, MPN and model, upper-cased, at least MIN_IDENTIFIER characters, no repeats."""
    found: list[str] = []
    for key in IDENTIFIER_KEYS:
        value = str(identity.get(key) or "").strip().upper()
        if len(value) >= MIN_IDENTIFIER and value not in found:
            found.append(value)
    return found


def product_identifier(identity: Mapping[str, str]) -> str | None:
    """The identifier publish stores: the most specific of GTIN, MPN and model, as the page wrote it."""
    return next((value.strip() for key in IDENTIFIER_KEYS if (value := identity.get(key)) and value.strip()), None)


def date_text(when: datetime, tz: tzinfo | None = None) -> str:
    """'20 November 2026' (no locale: the trace is English), on the local day: the server's
    time zone by default, the same day the browser shows for the same moment."""
    local = when.astimezone(tz)
    return f"{local.day} {MONTHS[local.month - 1]} {local.year}"


def found_summary(past: PastConfirmation, match: Match) -> str:
    how = "this page" if match == "url" else f"the same model number, {past.identifier}"
    return f"Found a confirmed result from {date_text(past.created_at)} ({how}): {describe_dims(past.dims)}"


def recalled_candidates(past: PastConfirmation, match: Match) -> list[Candidate]:
    """One chosen evidence item per side of the confirmed size."""
    field = "confirmed result, same page" if match == "url" else "confirmed result, same model number"
    evidence = f"Confirmed {describe_dims(past.dims)} on {date_text(past.created_at)}"
    url = past.source_url or past.canonical_url
    return [
        {"axis": AXIS_FOR_FIELD[k], "value_mm": float(v), "method": RECALL_METHOD, "field": field,  # type: ignore[arg-type]
         "evidence": evidence, "source_url": url, "chosen": True}
        for k, v in past.dims.items() if k != "shape"
    ]


def close_dims(a: Mapping[str, object] | None, b: Mapping[str, object] | None, within: float = AGREE_WITHIN) -> bool:
    """Same shape and every side within `within` (relative) of the other's."""
    if not a or not b or a.get("shape") != b.get("shape"):
        return False
    fields = SHAPE_FIELDS.get(str(a.get("shape")), ())
    for field in fields:
        x, y = a.get(field), b.get(field)
        if not isinstance(x, int | float) or not isinstance(y, int | float):
            return False
        if abs(x - y) > within * max(x, y):
            return False
    return True


def differs_warning(past: PastConfirmation, page_dims: Mapping[str, object] | None, missing: Sequence[str]) -> str | None:
    """A warning when the page gives a complete size of its own that doesn't match the confirmed one."""
    if not page_dims or missing or close_dims(past.dims, page_dims):
        return None
    return (f"The page itself gives {describe_dims(page_dims)}, not the confirmed "
            f"{describe_dims(past.dims)}: check it's the same variant")


def public_recall(recalled: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """What the confirm form (and GET /scans/{id}) may show: when, and how it matched; not the identifier."""
    if not recalled:
        return None
    return {"confirmed_at": recalled["confirmed_at"], "match": recalled["match"]}


def recall_update(
    past: PastConfirmation,
    match: Match,
    page_candidates: Sequence[Candidate] = (),
    warning: str | None = None,
) -> dict[str, Any]:
    """The state for the confirm form: the confirmed size, chosen, at high confidence (less a
    verifier warning if the page disagrees). The page's own candidates stay as unchosen evidence."""
    result = score([Base(CONFIRMED, f"a size confirmed on {date_text(past.created_at)}")], warned=warning is not None)
    others: list[Candidate] = [{**c, "chosen": False} for c in page_candidates]  # type: ignore[typeddict-item]
    if warning:
        for c in others:
            c["warning"] = "differs from the confirmed size"
    update: dict[str, Any] = {
        "dims": past.dims,
        "missing": [],
        "candidates": recalled_candidates(past, match) + others,
        "confidence": result.value,
        "confidence_level": result.level,
        "size_options": [],
        "source_texts": {},  # never in the checkpoint at the confirmation pause
        "retry_research": False,
        "recalled": {
            "confirmation_id": past.id,
            "confirmed_at": past.created_at.isoformat(),
            "match": match,
            "identifier": past.identifier,
            "source_method": past.source_method,
            "source_url": past.source_url,
        },
    }
    if past.category_id:
        update["category_id"] = past.category_id
    return update


def url_recall_input(past: PastConfirmation, url: str) -> dict[str, Any]:
    """Graph input for a scan recalled by its URL: the page isn't fetched, so its name comes from the row."""
    return {
        **recall_update(past, "url"),
        "page": {"url": url, "name": past.title, "images": []},
        "identity": {},
    }
