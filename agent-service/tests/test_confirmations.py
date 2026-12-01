"""Past confirmations (app/rag/confirmations.py): rows, identifiers, the recalled state; and the lookup queries."""

import asyncio
from datetime import UTC, datetime

import pytest

from app.db.queries import latest_confirmation_for_identifiers, latest_confirmation_for_url
from app.rag.confirmations import (
    PastConfirmation,
    close_dims,
    complete_dims,
    date_text,
    differs_warning,
    found_summary,
    lookup_identifiers,
    past_confirmation,
    product_identifier,
    public_recall,
    recall_update,
    recalled_candidates,
    url_recall_input,
)

WHEN = datetime(2026, 11, 20, 14, 5, tzinfo=UTC)
BOX = {"shape": "box", "length_mm": 600.0, "width_mm": 425.0, "height_mm": 1700.0}
ROW = {
    "id": 7, "created_at": WHEN, "canonical_url": "https://shop.test/products/wardrobe", "identifier": "W-100",
    "title": "Wardrobe W-100", "category_id": "wardrobe", "dims": BOX, "source_method": "json-ld",
    "source_url": "https://shop.test/products/wardrobe",
}
PAST = past_confirmation(ROW)
assert PAST is not None


def test_a_row_becomes_a_past_confirmation():
    assert PAST == PastConfirmation(7, WHEN, ROW["canonical_url"], "W-100", "Wardrobe W-100", "wardrobe", BOX,
                                    "json-ld", ROW["source_url"])
    assert past_confirmation(None) is None


@pytest.mark.parametrize("dims", [
    None,
    {"shape": "box", "length_mm": 600.0, "width_mm": 425.0},  # no height
    {"shape": "box", "length_mm": 600.0, "width_mm": 0, "height_mm": 1700.0},
    {"shape": "cylinder", "diameter_mm": True, "height_mm": 760.0},
    {"shape": "sphere", "diameter_mm": 300.0},
    "600x425x1700",
])
def test_rows_with_unusable_dims_are_skipped(dims):
    assert past_confirmation({**ROW, "dims": dims}) is None


def test_complete_dims_keeps_only_the_shapes_sides():
    assert complete_dims({"shape": "cylinder", "diameter_mm": 3050, "height_mm": 760, "width_mm": 1}) == {
        "shape": "cylinder", "diameter_mm": 3050.0, "height_mm": 760.0,
    }


def test_lookup_identifiers_are_gtin_mpn_and_model_but_never_the_sku():
    identity = {"brand": "Acme", "gtin": "0123456789012", "mpn": "w-100", "model": "W-100", "sku": "SKU-5555"}
    assert lookup_identifiers(identity) == ["0123456789012", "W-100"]  # upper-cased, no repeats
    assert lookup_identifiers({"model": "X1", "sku": "123456"}) == []  # too short; SKU ignored
    assert lookup_identifiers({}) == []


def test_product_identifier_is_the_most_specific_as_written():
    assert product_identifier({"mpn": " w-100 ", "model": "W-100"}) == "w-100"
    assert product_identifier({"sku": "123456"}) is None


def test_date_and_found_summary():
    assert date_text(WHEN) == "20 November 2026"
    assert found_summary(PAST, "url") == "Found a confirmed result from 20 November 2026 (this page): 600 × 425 × 1700 mm (box)"
    assert "(the same model number, W-100)" in found_summary(PAST, "identifier")


def test_recalled_candidates_cover_every_side():
    candidates = recalled_candidates(PAST, "identifier")
    assert [(c["axis"], c["value_mm"]) for c in candidates] == [("width", 600.0), ("depth", 425.0), ("height", 1700.0)]
    assert {c["method"] for c in candidates} == {"confirmation"}
    assert all(c["chosen"] for c in candidates)
    assert candidates[0]["field"] == "confirmed result, same model number"
    assert candidates[0]["evidence"] == "Confirmed 600 × 425 × 1700 mm (box) on 20 November 2026"
    assert candidates[0]["source_url"] == ROW["source_url"]


def test_a_user_entered_result_cites_its_page():
    past = past_confirmation({**ROW, "source_method": "user", "source_url": None})
    assert past is not None and recalled_candidates(past, "url")[0]["source_url"] == ROW["canonical_url"]


def test_close_dims_within_two_percent():
    assert close_dims(BOX, {**BOX, "height_mm": 1720.0})
    assert not close_dims(BOX, {**BOX, "height_mm": 1800.0})
    assert not close_dims(BOX, {"shape": "cylinder", "diameter_mm": 600.0, "height_mm": 1700.0})
    assert not close_dims(BOX, None)


def test_differs_warning_only_for_a_complete_different_page_size():
    other = {**BOX, "height_mm": 2000.0}
    assert differs_warning(PAST, other, []) is not None
    assert differs_warning(PAST, other, ["height_mm"]) is None  # the page's size isn't complete
    assert differs_warning(PAST, BOX, []) is None
    assert differs_warning(PAST, None, ["shape"]) is None


def test_recall_update_is_high_confidence_and_keeps_page_evidence_unchosen():
    page_candidate = {"axis": "height", "value_mm": 1700.0, "method": "json-ld", "field": "height",
                      "evidence": "170 CMT", "source_url": ROW["source_url"], "chosen": True}
    update = recall_update(PAST, "identifier", [page_candidate])  # type: ignore[list-item]
    assert update["dims"] == BOX and update["missing"] == [] and update["size_options"] == []
    assert (update["confidence"], update["confidence_level"]) == (0.95, "high")
    assert update["candidates"][-1] == {**page_candidate, "chosen": False}
    assert update["category_id"] == "wardrobe" and update["source_texts"] == {}
    assert update["recalled"] == {
        "confirmation_id": 7, "confirmed_at": WHEN.isoformat(), "match": "identifier", "identifier": "W-100",
        "source_method": "json-ld", "source_url": ROW["source_url"],
    }
    assert public_recall(update["recalled"]) == {"confirmed_at": WHEN.isoformat(), "match": "identifier"}
    assert public_recall(None) is None


def test_a_disagreeing_page_lowers_the_confidence():
    page_candidate = {"axis": "height", "value_mm": 2000.0, "method": "json-ld", "field": "height",
                      "evidence": "200 CMT", "source_url": ROW["source_url"]}
    update = recall_update(PAST, "identifier", [page_candidate], warning="differs")  # type: ignore[list-item]
    assert (update["confidence"], update["confidence_level"]) == (0.65, "medium")
    assert update["candidates"][-1]["warning"] == "differs from the confirmed size"


def test_url_recall_input_names_the_page_from_the_row():
    graph_input = url_recall_input(PAST, "https://shop.test/products/wardrobe?utm_source=x")
    assert graph_input["page"] == {"url": "https://shop.test/products/wardrobe?utm_source=x",
                                   "name": "Wardrobe W-100", "images": []}
    assert graph_input["identity"] == {} and graph_input["recalled"]["match"] == "url"


# --- the lookup queries ------------------------------------------------------------------------------


class Conn:
    def __init__(self, row=None):
        self.calls, self.row = [], row

    async def execute(self, query, params):
        self.calls.append((query, params))
        row = self.row

        class Cursor:
            async def fetchone(self):
                return row

        return Cursor()


def test_lookup_by_url_takes_the_newest():
    conn = Conn(ROW)
    assert asyncio.run(latest_confirmation_for_url(conn, ROW["canonical_url"])) == ROW  # type: ignore[arg-type]
    (query, params), = conn.calls
    assert "where canonical_url = %s order by created_at desc limit 1" in query
    assert params == (ROW["canonical_url"],)


def test_lookup_by_identifier_ignores_case():
    conn = Conn(None)
    assert asyncio.run(latest_confirmation_for_identifiers(conn, ["W-100", "0123456789012"])) is None  # type: ignore[arg-type]
    (query, params), = conn.calls
    assert "where upper(identifier) = any(%s) order by created_at desc limit 1" in query
    assert params == (["W-100", "0123456789012"],)


def test_lookup_by_no_identifiers_asks_nothing():
    conn = Conn(ROW)
    assert asyncio.run(latest_confirmation_for_identifiers(conn, [])) is None  # type: ignore[arg-type]
    assert conn.calls == []


def test_date_text_uses_the_local_day_not_utc():
    # Rehearsal 2026-12-02: 23:00 UTC on 1 December is already 2 December in Tbilisi (UTC+4), the
    # date the confirm form shows (the browser's local day). The trace and evidence must agree.
    from datetime import timedelta, timezone

    late = datetime(2026, 12, 1, 23, 0, tzinfo=UTC)
    assert date_text(late, timezone(timedelta(hours=4))) == "2 December 2026"
    assert date_text(late, UTC) == "1 December 2026"
