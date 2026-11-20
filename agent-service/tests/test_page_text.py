from app.tools.page_text import html_fragment_text, visible_text


def test_blocks_become_lines_and_hidden_parts_are_dropped():
    page = (
        "<html><head><title>T</title><style>p{}</style></head><body>"
        "<h1>Desk</h1><p>Solid<br>oak</p><script>var w = '999 cm';</script>"
        "<noscript>enable js</noscript><!-- 500 x 500 cm --><span>in</span>line"
        "</body></html>"
    )
    assert visible_text(page) == "Desk\nSolid\noak\ninline"


def test_spec_tables_read_as_label_value_lines():
    page = (
        "<table><tr><th>Width</th><td>120&nbsp;cm</td></tr>"
        "<tr><td>Height:</td><td>75 cm</td></tr>"
        "<tr><td>a</td><td>b</td><td>c</td></tr></table>"
        "<dl><dt>Depth</dt><dd>60 cm</dd><dt>Colour</dt><dd>Oak</dd></dl>"
    )
    assert visible_text(f"<html><body>{page}</body></html>") == (
        "Width: 120 cm\nHeight: 75 cm\na | b | c\nDepth: 60 cm\nColour: Oak"
    )


def test_georgian_and_russian_text_survive():
    page = "<html><body><li>სიმაღლე: 170 სმ</li><li>Высота: 170 см</li></body></html>"
    assert visible_text(page) == "სიმაღლე: 170 სმ\nВысота: 170 см"


def test_xml_declaration_and_empty_input():
    assert visible_text('<?xml version="1.0" encoding="utf-8"?><html><body><p>ok</p></body></html>') == "ok"
    assert visible_text("") == ""
    assert visible_text("   ") == ""


def test_long_pages_are_capped():
    page = "<html><body>" + "<p>word</p>" * 1000 + "</body></html>"
    assert len(visible_text(page, max_chars=100)) == 100


def test_description_fragments():
    assert html_fragment_text("<p>Width: 120 cm</p><p>Height: 75 cm</p>") == "Width: 120 cm\nHeight: 75 cm"
    assert html_fragment_text("plain   text\n\n second") == "plain text\nsecond"
