"""The regex dimension parser on page text in English, Georgian and Russian."""

import pytest

from app.tools.regex_dims import TextMatch, find_dimensions, label_axis, order_hint, size_kind, to_dimensions


def sizes(text: str) -> list[dict[str, float]]:
    """Each match as {axis: mm} ('?' for an unknown axis; a range as its upper end)."""
    return [{(v.axis or "?"): v.max_mm for v in m.values} for m in find_dimensions(text)]


def one(text: str) -> TextMatch:
    (match,) = find_dimensions(text)
    return match


BOX = {"width": 1200.0, "depth": 600.0, "height": 750.0}


# --- groups --------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "120 x 60 x 75 cm",
    "120x60x75cm",
    "120 × 60 × 75 cm",
    "120 X 60 X 75 CM",
    "120 * 60 * 75 cm",
    "120 х 60 х 75 см",  # Cyrillic х and см
    "120 cm x 60 cm x 75 cm",
    "1200 x 600 x 750 mm",
    "1,2 x 0,6 x 0,75 m",
    "1.2 x 0.6 x 0.75 m",
    "120 by 60 by 75 cm",
    "120 x 60 x 75 სმ",
    "1200x600x750 მმ",
    "120 x 60 x 75 сантиметров",
])
def test_triples_in_every_notation(text):
    assert sizes(text) == [BOX]


def test_unlabelled_triple_is_read_as_width_depth_height_and_marked_assumed():
    match = one("Size: 120 x 60 x 75 cm")
    assert match.order == "assumed"
    assert match.evidence == "120 x 60 x 75 cm"


def test_inches():
    assert sizes("47 x 24 x 30 in") == [{"width": 1193.8, "depth": 609.6, "height": 762.0}]
    assert sizes('47" x 24" x 30"') == [{"width": 1193.8, "depth": 609.6, "height": 762.0}]


def test_decimal_comma_and_point():
    assert sizes("60×42,5×170 см") == [{"width": 600.0, "depth": 425.0, "height": 1700.0}]
    assert sizes("60x42.5x170 cm") == [{"width": 600.0, "depth": 425.0, "height": 1700.0}]


def test_thousands_separators():
    assert sizes("1 200 x 600 x 750 мм") == [BOX]
    assert sizes("1,200 x 600 x 750 mm") == [BOX]


def test_inline_labels():
    match = one("W120 x D60 x H75 cm")
    assert sizes("W120 x D60 x H75 cm") == [BOX]
    assert match.order == "labels"
    assert sizes("H 75 x W 120 x D 60 cm") == [{"height": 750.0, "width": 1200.0, "depth": 600.0}]
    assert sizes("L200 x W90 x H45 cm") == [{"length": 2000.0, "width": 900.0, "height": 450.0}]
    assert sizes("Ш60×Г40×В170 см") == [{"width": 600.0, "depth": 400.0, "height": 1700.0}]


def test_diameter_by_height():
    assert sizes("Ø30 x 20 cm") == [{"diameter": 300.0, "height": 200.0}]
    assert sizes("⌀ 30 x 20 см") == [{"diameter": 300.0, "height": 200.0}]
    assert sizes("Ø30 x H20 cm") == [{"diameter": 300.0, "height": 200.0}]


@pytest.mark.parametrize("text, axes", [
    ("Dimensions (WxDxH): 120 x 60 x 75 cm", ("width", "depth", "height")),
    ("Dimensions (LxWxH): 200 x 90 x 45 cm", ("length", "width", "height")),
    ("Размеры (Ш×В×Г): 60×170×42 см", ("width", "height", "depth")),
    ("Габариты ДхШхВ: 200х90х45 см", ("length", "width", "height")),
    ("ზომები (სიგანეxსიღრმეxსიმაღლე): 440*430*850 მმ", ("width", "depth", "height")),
    ("ზომა (სიმაღლე x სიგანე x სიღრმე): 170 x 60 x 42 სმ", ("height", "width", "depth")),
    ("120 x 60 x 75 cm (W x D x H)", ("width", "depth", "height")),
    ("Size (W/H): 120/75 cm", None),  # "/" separates values only in the hint, not between numbers
])
def test_order_hints(text, axes):
    matches = find_dimensions(text)
    if axes is None:
        assert all(m.order != "hint" for m in matches)
        return
    (match,) = matches
    assert match.order == "hint"
    assert tuple(v.axis for v in match.values) == axes


def test_minifridge_line_from_isurve():
    match = one("ზომები (სიგანეxსიღრმეxსიმაღლე): 440*430*850 მმ")
    assert match.by_axis()["height"].max_mm == 850.0
    assert match.evidence == "440*430*850 მმ"


def test_unit_from_the_label():
    assert sizes("Dimensions (cm): 120 x 60 x 75") == [BOX]
    assert sizes("Размеры, см: 120 x 60 x 75") == [BOX]
    assert sizes("Dimensions in cm: 120 x 60 x 75") == [BOX]
    assert sizes("Размеры в см: 120 x 60 x 75") == [BOX]
    assert sizes("ზომები (სმ): 120 x 60 x 75") == [BOX]


def test_mixed_units_take_the_unit_that_follows():
    assert sizes("120 x 60 cm x 750 mm") == [BOX]


def test_unlabelled_pair_keeps_unknown_axes():
    match = one("120 x 60 cm")
    assert match.order == "unknown"
    assert not match.axes_known
    assert to_dimensions(match) == []
    assert sizes("120 x 60 cm") == [{"?": 600.0}]  # both axes '?': the dict keeps the last


def test_pair_with_hint():
    assert sizes("Size (W x H): 120 x 75 cm") == [{"width": 1200.0, "height": 750.0}]


@pytest.mark.parametrize("text", [
    "120 x 60 x 75",  # no unit anywhere
    "4 x 60 W",  # light bulbs
    "Model 2x2x2 LED",
    "Pixel ratio 1920 x 1080",
    "1 x 2 x 3 x 4 cm",  # four numbers: not a product size
    "Area: 20 м²",
    "Volume 2.6 ლ",
    "Weight 20 kg",
])
def test_things_that_are_not_sizes(text):
    assert [m for m in find_dimensions(text) if m.axes_known] == []


# --- labelled values -------------------------------------------------------------------------


@pytest.mark.parametrize("text, axis, mm", [
    ("Width: 120 cm", "width", 1200.0),
    ("Height 75cm", "height", 750.0),
    ("Depth - 60 cm", "depth", 600.0),
    ("Length: 2 m", "length", 2000.0),
    ("Diameter: 30 cm", "diameter", 300.0),
    ("Dia. 30 cm", "diameter", 300.0),
    ("Ø 305 cm", "diameter", 3050.0),
    ("Ø305cm", "diameter", 3050.0),
    ("W 120 cm", "width", 1200.0),
    ("H: 75 cm", "height", 750.0),
    ("სიგრძე 120 სმ", "length", 1200.0),
    ("სიმაღლე: 170 სმ", "height", 1700.0),
    ("სიგანე 60 სმ", "width", 600.0),
    ("სიღრმე: 42.5 სმ", "depth", 425.0),
    ("დიამეტრი: 20 სმ", "diameter", 200.0),
    ("სიმაღლით 75 სმ", "height", 750.0),
    ("Длина 120 см", "length", 1200.0),
    ("Ширина: 60 см", "width", 600.0),
    ("Высота 75 см", "height", 750.0),
    ("Глубина 42,5 см", "depth", 425.0),
    ("Диаметр 30 см", "diameter", 300.0),
    ("Высота (см): 75", "height", 750.0),
    ("Width (cm): 120", "width", 1200.0),
    ("Ширина, мм: 600", "width", 600.0),
    ("Overall width: 120 cm", "width", 1200.0),
    ("Общая высота: 75 см", "height", 750.0),
    ("საერთო სიმაღლე: 75 სმ", "height", 750.0),
    ("Ш: 60 см", "width", 600.0),
    ("120 cm wide", "width", 1200.0),
    ("75 cm high", "height", 750.0),
    ("75 cm tall", "height", 750.0),
    ("60 cm deep", "depth", 600.0),
    ("2 m long", "length", 2000.0),
    ("30 cm in diameter", "diameter", 300.0),
])
def test_labelled_values(text, axis, mm):
    match = one(text)
    assert match.order == "labels"
    assert {v.axis: v.max_mm for v in match.values} == {axis: mm}
    assert match.evidence == text


@pytest.mark.parametrize("text", [
    "W 120 cm, D 60 cm, H 75 cm",
    "W: 120 cm; D: 60 cm; H: 75 cm",
    "Width 120 cm | Depth 60 cm | Height 75 cm",
    "Width: 120 cm\nDepth: 60 cm\nHeight: 75 cm",
    "120 cm wide, 60 cm deep and 75 cm high",
])
def test_neighbouring_labels_merge_into_one_match(text):
    match = one(text)
    assert {v.axis: v.max_mm for v in match.values} == BOX
    assert match.evidence == text


def test_georgian_and_russian_spec_lists_merge():
    assert sizes("სიგრძე 120 სმ\nსიმაღლე 75 სმ\nსიგანე 60 სმ") == [{"length": 1200.0, "height": 750.0, "width": 600.0}]
    assert sizes("Длина 120 см, Ширина 60 см, Высота 75 см") == [{"length": 1200.0, "width": 600.0, "height": 750.0}]


def test_spec_rows_merge_across_unrelated_short_rows():
    assert sizes("Width: 120 cm\nWeight: 20 kg\nColour: oak\nHeight: 75 cm") == [{"width": 1200.0, "height": 750.0}]


def test_the_same_axis_twice_starts_a_new_match():
    assert sizes("Width: 120 cm, Width: 140 cm") == [{"width": 1200.0}, {"width": 1400.0}]


@pytest.mark.parametrize("text", [
    "Seat height: 45 cm",
    "Высота сиденья: 45 см",
    "სავარძლის სიმაღლე: 45 სმ",
    "Inner diameter: 20 cm",
    "Длина кабеля 1,5 м",
    "Height adjustable in 3 steps",
    "в 75 см от стены",  # the Russian preposition, not a height
    "В 75 см от стены",
    "Width and height are 120 cm",
    "Screen diagonal 55 in",
    "Height: 75",  # no unit
    "120 cm",  # a lone length
])
def test_labels_that_describe_something_else(text):
    assert find_dimensions(text) == []


def test_label_axis():
    assert label_axis("Ширина") == "width"
    assert label_axis("სიმაღლით") == "height"
    assert label_axis("Dia.") == "diameter"
    assert label_axis("Ø") == "diameter"
    assert label_axis("Weight") is None


# --- ranges ----------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Height: 120-150 cm",
    "Height: 120–150 cm",
    "Height 120 - 150 cm",
    "Height: 120 to 150 cm",
    "Высота: от 120 до 150 см",
    "სიმაღლე: 120-150 სმ",
    "Height adjustable 120-150 cm",
])
def test_ranges(text):
    (value,) = one(text).values
    assert (value.axis, value.min_mm, value.max_mm) == ("height", 1200.0, 1500.0)
    assert value.is_range


def test_range_inside_a_group():
    match = one("120-150 x 60 x 75 cm")
    width = match.by_axis()["width"]
    assert (width.min_mm, width.max_mm) == (1200.0, 1500.0)
    assert match.by_axis()["height"].max_mm == 750.0


def test_range_becomes_a_dimension_with_its_lower_end():
    (dim,) = to_dimensions(one("Height: 120-150 cm"))
    assert (dim.value_mm, dim.min_mm) == (1500.0, 1200.0)
    assert to_dimensions(one("Height: 75 cm"))[0].min_mm is None


# --- packed vs assembled -----------------------------------------------------------------


@pytest.mark.parametrize("text, word", [
    ("Package dimensions: 125 x 65 x 20 cm", "Package"),
    ("Packaging size: 125 x 65 x 20 cm", "Packaging"),
    ("Box size: 125 x 65 x 20 cm", "Box"),
    ("Shipping dimensions: 125 x 65 x 20 cm", "Shipping"),
    ("125 x 65 x 20 cm (packed)", "packed"),
    ("Размеры в упаковке: 125x65x20 см", "упаковке"),
    ("Упаковка: 125x65x20 см", "Упаковка"),
    ("Размер коробки: 125x65x20 см", "коробки"),
    ("შეფუთვის ზომები: 125x65x20 სმ", "შეფუთვის"),
    ("შეფუთვა: 125x65x20 სმ", "შეფუთვა"),
    ("Высота в упаковке: 20 см", "упаковке"),
    ("Package height: 20 cm", "Package"),
])
def test_packed_size_words_are_flagged(text, word):
    match = one(text)
    assert match.packed
    assert match.size_word == word


def test_packed_heading_above_the_rows():
    match = one("Package dimensions\nWidth: 125 cm\nHeight: 20 cm")
    assert match.packed
    assert {v.axis for v in match.values} == {"width", "height"}


@pytest.mark.parametrize("text", [
    "Assembled: 120 x 60 x 75 cm",
    "Размеры без упаковки: 120x60x75 см",
    "Размеры в собранном виде: 120x60x75 см",
    "ზომები შეფუთვის გარეშე: 120x60x75 სმ",
    "Dimensions without packaging: 120 x 60 x 75 cm",
])
def test_assembled_words_win_over_the_packed_word_inside_them(text):
    match = one(text)
    assert match.size_kind == "assembled"
    assert not match.packed


def test_plain_size_has_no_size_word():
    match = one("Dimensions: 120 x 60 x 75 cm")
    assert match.size_kind is None and match.size_word is None


def test_packed_and_assembled_on_one_page():
    text = "Размеры в упаковке: 125x65x20 см\nРазмеры без упаковки: 120x60x75 см"
    packed, assembled = find_dimensions(text)
    assert packed.packed and packed.by_axis()["height"].max_mm == 200.0
    assert assembled.size_kind == "assembled" and assembled.by_axis()["height"].max_mm == 750.0


def test_product_and_package_in_one_sentence():
    product, package = find_dimensions("Product: 120 x 60 x 75 cm. Package: 125 x 65 x 20 cm")
    assert not product.packed
    assert package.packed


def test_a_spec_row_above_is_not_a_heading():
    """'Package weight: 5 kg' on the line above doesn't make the next row a packed size."""
    assert not one("Package weight: 5 kg\nWidth: 120 cm").packed


def test_packed_flag_carries_into_dimensions():
    dims = to_dimensions(one("Package dimensions: 125 x 65 x 20 cm"))
    assert all(d.packed for d in dims)
    assert dims[0].syntax == "regex"
    assert dims[0].raw == "125 x 65 x 20 cm"


def test_size_kind_looks_at_the_nearest_word():
    text = "Packed: 125x65x20 cm. Assembled 120x60x75 cm"
    start = text.index("120")
    assert size_kind(text, start, len(text)) == ("assembled", "Assembled")


# --- several sizes on one page ---------------------------------------------------------------


def test_two_sizes_on_one_page():
    text = "Table 120 x 60 x 75 cm.\nThe bigger model: 160 x 80 x 75 cm."
    assert sizes(text) == [BOX, {"width": 1600.0, "depth": 800.0, "height": 750.0}]


def test_repeated_size_is_reported_once():
    text = "Dimensions: 120 x 60 x 75 cm\n...\nSpecifications\nSize: 120x60x75cm"
    assert sizes(text) == [BOX]


def test_matches_come_in_reading_order_with_positions():
    text = "Width: 140 cm. Also 120 x 60 x 75 cm"
    first, second = find_dimensions(text)
    assert first.start < second.start
    assert text[second.start:second.end] == second.evidence


def test_long_page_text():
    text = ("Lorem ipsum dolor sit amet. " * 400) + "\nDimensions: 120 x 60 x 75 cm\n" + ("Footer text. " * 400)
    assert sizes(text) == [BOX]


# --- order hints and conversion -------------------------------------------------------------


def test_order_hint_needs_the_same_count():
    text = "Dimensions (W x H): 120 x 60 x 75 cm"
    start = text.index("120")
    assert order_hint(text, start, len(text), 3) is None
    assert order_hint(text, start, len(text), 2) == ("width", "height")


def test_to_dimensions_notes_how_axes_were_read():
    assumed = to_dimensions(one("120 x 60 x 75 cm"), where="page text")
    assert assumed[0].field == "page text (read as width × depth × height)"
    hinted = to_dimensions(one("Dimensions (LxWxH): 200 x 90 x 45 cm"))
    assert hinted[0].field == "page text (axis order from the page)"
    labelled = to_dimensions(one("Width: 120 cm"), method="shopify", where="Shopify product data")
    assert (labelled[0].syntax, labelled[0].field) == ("shopify", "Shopify product data")


# --- lines from real store pages (eval/fixtures) -----------------------------------------------


@pytest.mark.parametrize("text, value", [("21 5/8", 21.625), ("17 3/4", 17.75), ("21 ¾", 21.75), ("29 ½", 29.5), ("42,5", 42.5), ("7", 7.0)])
def test_parse_quantity(text, value):
    from app.tools.regex_dims import parse_quantity
    assert parse_quantity(text) == value


def test_inch_fractions_with_labels_glued_to_numbers():
    """IKEA US: 'Length21 5/8 "'."""
    assert sizes('Length21 5/8 "\nWidth21 5/8 "\nHeight17 3/4 "') == [{"length": 549.275, "width": 549.275, "height": 450.85}]
    assert sizes('Width: 21 ¾ "') == [{"width": 552.45}]
    assert sizes("21 5/8 x 21 5/8 x 17 3/4 in") == [{"width": 549.275, "depth": 549.275, "height": 450.85}]


def test_cyrillic_x_glued_to_the_unit():
    """divan.ru: 'Длина 90 смхШирина 90 смхВысота 75 см'."""
    match = one("Размеры: Длина 90 смхШирина 90 смхВысота 75 см")
    assert {v.axis: v.max_mm for v in match.values} == {"length": 900.0, "width": 900.0, "height": 750.0}
    assert sizes("90смх90смх75см") == [{"width": 900.0, "depth": 900.0, "height": 750.0}]


def test_glued_unit_does_not_swallow_ordinary_words():
    assert find_dimensions("5 мхов") == []  # "м" followed by a word that starts with х


def test_order_hint_in_a_heading_line_above():
    """alta.ge: the hint and the numbers are separate lines of a spec list."""
    match = one("ზომები\nზომები (სიმაღლე x სიგანე x სიღრმე):\n185.3 x 59.5 x 65.8 cm\nწონა")
    assert match.order == "hint"
    assert {v.axis: v.max_mm for v in match.values} == {"height": 1853.0, "width": 595.0, "depth": 658.0}


def test_unit_in_a_heading_line_above():
    assert sizes("Dimensions (cm):\n120 x 60 x 75") == [BOX]


def test_a_spec_row_above_gives_no_hint():
    first, second = find_dimensions("Size (W x H): 50 x 70 cm\n120 x 60 x 75 cm")
    assert first.order == "hint"
    assert second.order == "assumed"  # the line above is a row with digits, not a heading


@pytest.mark.parametrize("text, kind", [
    ("Size assembled: Width: 80 cm, Length: 130 cm, Height: 75 cm", "assembled"),
    ("Size unassembled: Width: 85 cm, Length: 138 cm, Height: 11 cm", "packed"),
    ("ზომა აწყობილი: დიამეტრი: 120 სმ, სიმაღლე: 75 სმ", "assembled"),
    ("ზომა ასაწყობი: სიგანე: 127 სმ, სიგრძე: 127 სმ, სიმაღლე: 27 სმ", "packed"),
    ("Размеры в разобранном виде: 85x138x11 см", "packed"),
    ("Disassembled: 85 x 138 x 11 cm", "packed"),
])
def test_flat_pack_sizes_are_packed(text, kind):
    assert one(text).size_kind == kind


def test_jysk_assembled_and_flat_pack_rows():
    text = (
        "ზომა აწყობილი: დიამეტრი: 120 სმ, სიმაღლე: 75 სმ\n"
        "აწყობის სტატუსი: ასაწყობი\n"
        "ზომა ასაწყობი: სიგანე: 127 სმ, სიგრძე: 127 სმ, სიმაღლე: 27 სმ"
    )
    assembled, flat = find_dimensions(text)
    assert assembled.by_axis().keys() == {"diameter", "height"} and assembled.size_kind == "assembled"
    assert flat.packed and flat.by_axis()["height"].max_mm == 270.0


def test_part_rows_are_skipped_and_the_overall_size_stays():
    """divan.ru sofa: the overall size, then the sleeping area, the seat and the unfolded size."""
    text = (
        "Размеры: Длина 220 смхШирина 110 смхВысота 95 см\n"
        "Спальное место: Длина 200 смхШирина 150 смхВысота 46 см\n"
        "Посадочное место: Длина 200 смхГлубина 64 смхВысота 46 см\n"
        "В разложенном виде: Длина 220 смхШирина 153 см"
    )
    assert sizes(text) == [{"length": 2200.0, "width": 1100.0, "height": 950.0}]


@pytest.mark.parametrize("text", ["Seat: Height 45 cm", "Сиденье: Высота 45 см", "Table top: Width 120 cm"])
def test_row_titles_that_name_a_part(text):
    assert find_dimensions(text) == []


@pytest.mark.parametrize("text", [
    "Dimensions: Width 120 cm", "Размеры: Длина 220 см", "ზომა აწყობილი: სიგანე: 120 სმ",
    "Size assembled: Width: 80 cm", "Product dimensions: Width 120 cm", "Package: Width 125 cm",
])
def test_row_titles_that_name_the_whole(text):
    assert len(find_dimensions(text)) == 1


def test_a_rejected_label_does_not_hide_the_next_one():
    assert sizes("В разложенном: Длина 220 см") == []  # the row title names a state of the product
    assert sizes("В 2 вариантах. Длина 220 см") == [{"length": 2200.0}]


# --- the second batch of store pages ---------------------------------------------------------


def test_metric_conversion_in_brackets():
    """The Brick: 'Width: 59.06" (150.0 cm)' rows merge, and the exact metric figure is used."""
    text = 'Dimensions\nWidth: 59.06" (150.0 cm)\nHeight: 29.53" (75.0 cm)\nDepth: 35.43" (90.0 cm)'
    match = one(text)
    assert {v.axis: v.max_mm for v in match.values} == {"width": 1500.0, "height": 750.0, "depth": 900.0}
    assert match.evidence.startswith('Width: 59.06" (150.0 cm)')


def test_shipping_rows_under_a_heading_are_packed():
    text = 'Shipping Dimensions\nWidth: 62.99" (160.0 cm)\nHeight: 4.92" (12.5 cm)\nDepth: 38.19" (97.0 cm)'
    assert one(text).packed


def test_curly_inch_marks_and_trailing_axis_letters():
    """floydhome.com: 'Overall 16” W x 13” L x 7” H'."""
    match = one("Overall 16” W x 13” L x 7” H")
    assert match.order == "labels"
    assert {v.axis: v.max_mm for v in match.values} == {"width": 406.4, "length": 330.2, "height": 177.8}
    assert sizes('Overall: 67” W x 86" D x 31.5” H') == [{"width": 1701.8, "depth": 2184.4, "height": 800.1}]


def test_trailing_letter_must_stand_alone():
    assert one("120 x 60 x 75 cm Dining table").order == "assumed"


def test_unit_from_the_row_title():
    """mozaikdesign.com: 'Dimensions (cm): Height: 41.5 x Width: 41 x Length: 78.5'."""
    match = one("Dimensions (cm): Height: 41.5 x Width: 41 x Length: 78.5")
    assert {v.axis: v.max_mm for v in match.values} == {"height": 415.0, "width": 410.0, "length": 785.0}
    assert match.evidence == "Height: 41.5 x Width: 41 x Length: 78.5"
    assert sizes("Размеры, см: Высота: 75") == [{"height": 750.0}]
