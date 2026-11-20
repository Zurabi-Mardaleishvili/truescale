"""How parse_structured combines its sources (app/graph/ingest.py)."""

from app.graph.ingest import Selection, SourcedMatch, add_regex, add_structured, compatible, describe_unlabelled, pick_match
from app.tools.jsonld import Dimension
from app.tools.regex_dims import find_dimensions


def dim(axis, mm, syntax="json-ld", packed=False) -> Dimension:
    return Dimension(axis, mm, syntax, axis, f"{mm / 10:g} cm", packed=packed)


def matches(text: str, where: str = "page text") -> list[SourcedMatch]:
    return [SourcedMatch(m, where) for m in find_dimensions(text)]


def test_structured_values_fill_axes_in_order():
    selection = Selection()
    add_structured(selection, [dim("width", 600, "shopify")])
    add_structured(selection, [dim("width", 650), dim("height", 1700)])
    assert selection.mm() == {"width": 600, "height": 1700}
    assert selection.notes == []  # different sources: not a conflict within one source


def test_conflicts_within_one_source_are_noted():
    selection = Selection()
    add_structured(selection, [dim("width", 600), dim("width", 650)])
    assert selection.notes == [("warning", "The page gives more than one width; using 600 mm")]


def test_unpacked_values_win_over_packed_ones():
    selection = Selection()
    add_structured(selection, [dim("height", 200, packed=True), dim("height", 750)])
    assert selection.mm() == {"height": 750}


def test_complete():
    selection = Selection()
    add_structured(selection, [dim("width", 600), dim("depth", 425)])
    assert not selection.complete()
    add_structured(selection, [dim("height", 1700)])
    assert selection.complete()


def test_regex_uses_one_match_whole():
    selection = Selection()
    add_regex(selection, matches("Width: 140 cm\n\nTable 120 x 60 x 75 cm"))
    # The triple fills three axes; the lone width would fill one: the triple wins.
    assert selection.mm() == {"width": 1200, "depth": 600, "height": 750}
    assert ("warning", "The page lists more than one size; using “120 x 60 x 75 cm”") in selection.notes
    assert ("decision", "Read “120 x 60 x 75 cm” as width × depth × height") in selection.notes


def test_regex_prefers_the_assembled_size():
    selection = Selection()
    add_regex(selection, matches("Package: 125 x 65 x 20 cm\nProduct: 120 x 60 x 75 cm"))
    assert selection.mm()["height"] == 750


def test_regex_uses_a_packed_size_only_as_a_last_resort():
    selection = Selection()
    add_regex(selection, matches("Package dimensions: 125 x 65 x 20 cm"))
    assert selection.mm() == {"width": 1250, "depth": 650, "height": 200}
    assert selection.notes[0] == ("warning", "Only a packed size was found (“125 x 65 x 20 cm”, near “Package”)")
    assert all(c["packed"] for c in selection.candidates("https://shop.test/p"))


def test_regex_only_fills_missing_axes_and_must_agree():
    selection = Selection()
    add_structured(selection, [dim("width", 1200), dim("depth", 600)])
    add_regex(selection, matches("Size: 150 x 70 x 80 cm\nHeight: 75 cm"))
    # The triple disagrees on width and depth, so the height line is used.
    assert selection.mm() == {"width": 1200, "depth": 600, "height": 750}


def test_regex_within_two_percent_agrees():
    selection = Selection()
    add_structured(selection, [dim("width", 1200)])
    add_regex(selection, matches("121 x 60 x 75 cm"))
    assert selection.mm() == {"width": 1200, "depth": 600, "height": 750}  # the structured width stays


def test_cylinder_and_box_are_not_mixed():
    (box,) = find_dimensions("120 x 60 x 75 cm")
    (height,) = find_dimensions("Height: 30 cm")
    assert not compatible(box, {"diameter": dim("diameter", 200)})
    assert compatible(height, {"diameter": dim("diameter", 200)})
    (cylinder,) = find_dimensions("Ø30 x 20 cm")
    assert not compatible(cylinder, {"width": dim("width", 600)})


def test_nothing_new_is_not_compatible():
    (width,) = find_dimensions("Width: 60 cm")
    assert not compatible(width, {"width": dim("width", 600)})


def test_pick_match_ignores_unknown_axes():
    assert pick_match(matches("120 x 60 cm"), {}) is None


def test_candidates_flag_the_chosen_values_once():
    selection = Selection()
    add_structured(selection, [dim("height", 1700)])
    add_regex(selection, matches("Height: 170 cm\nWidth: 60 cm"))
    candidates = selection.candidates("https://shop.test/p")
    assert [(c["axis"], c["value_mm"], c["method"], c["chosen"]) for c in candidates] == [
        ("height", 1700, "json-ld", True),
        ("width", 600, "regex", True),
    ]


def test_range_candidates_carry_their_lower_end():
    selection = Selection()
    add_regex(selection, matches("Height: 120-150 cm"))
    (candidate,) = selection.candidates("https://shop.test/p")
    assert (candidate["value_mm"], candidate["min_mm"]) == (1500, 1200)


def test_describe_unlabelled():
    assert describe_unlabelled(matches("Poster 50 x 70 cm")) == "Also saw “50 x 70 cm” without axis labels; not used"
    assert describe_unlabelled(matches("Width: 50 cm")) is None


# --- round products ------------------------------------------------------------------------


def round_selection(name, text="", width=650.0, length=650.0) -> Selection:
    from app.graph.ingest import apply_round_shape
    selection = Selection()
    add_structured(selection, [dim("width", width), dim("length", length), dim("height", 450)])
    apply_round_shape(selection, name, text)
    return selection


def test_equal_sides_on_a_round_product_become_a_cylinder():
    selection = round_selection("Lotus wood coffee table in solid oak wood, Ø 65 cm")
    assert selection.mm() == {"diameter": 650, "height": 450}
    assert selection.notes[-1][0] == "decision" and "read as a cylinder" in selection.notes[-1][1]
    chosen = [c for c in selection.candidates("https://shop.test/p") if c["chosen"]]
    assert {c["axis"] for c in chosen} == {"diameter", "height"}


def test_round_shape_line_in_the_text():
    assert round_selection("Кухонный стол Таргет 90", "Вид: Кухонный\nФорма: Круглая").mm()["diameter"] == 650
    assert round_selection("მაგიდა", "ფორმა: მრგვალი").mm()["diameter"] == 650
    assert round_selection("Table", "Shape: Round").mm()["diameter"] == 650


def test_not_round_stays_a_box():
    assert "diameter" not in round_selection("Square table 65").mm()
    assert "diameter" not in round_selection("Table with rounded corners").mm()
    assert "diameter" not in round_selection("Round table", width=650, length=900).mm()  # an oval
    assert "diameter" not in round_selection("Table", "Form: Rectangular").mm()


def test_a_named_order_beats_an_assumed_one():
    """hoff.ru: the title's '80х75х80 см' (assumed order) vs the spec row 'Размер (ШхВхГ): 80х75х80 см'."""
    selection = Selection()
    add_regex(selection, matches("Стол раздвижной Торри 80х75х80 см\nРазмер (ШхВхГ): 80х75х80 см"))
    assert selection.mm() == {"width": 800, "height": 750, "depth": 800}
