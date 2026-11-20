"""A page's visible text, one block per line (for the regex parser, identity and, later, Haiku).

Scripts, styles and other non-visible elements are dropped. Two-cell table
rows and <dt>/<dd> pairs become "label: value" lines, so spec tables read
like "Width: 120 cm". Plan section 3.8: send cleaned text, not raw HTML.
"""

import re

from lxml import etree, html

MAX_CHARS = 200_000

# <button> stays: accordion headings such as IKEA's "Packaging" are buttons.
DROPPED_TAGS = ("script", "style", "noscript", "template", "svg", "iframe", "head", "select")
BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset",
    "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
    "li", "main", "nav", "ol", "p", "pre", "section", "summary", "table", "tbody", "thead", "tfoot",
    "tr", "ul", "option",
})

_SPACES = re.compile(r"[ \t\r\f\v   ​]+")
_DOUBLE_COLON = re.compile(r":\s*:")


def _parse(source: str) -> html.HtmlElement | None:
    if not source.strip():
        return None
    try:
        return html.document_fromstring(source)
    except ValueError:  # a unicode string with an XML encoding declaration
        return html.document_fromstring(source.encode("utf-8"))
    except etree.ParserError:
        return None


def _mark_rows(root: html.HtmlElement) -> None:
    """'<tr><th>Width</th><td>120 cm</td></tr>' → 'Width: 120 cm'; wider rows get ' | '."""
    for row in root.iter("tr"):
        cells = [c for c in row if c.tag in ("th", "td")]
        joiner = ": " if len(cells) == 2 else " | "
        for cell in cells[:-1]:
            cell.tail = joiner + (cell.tail or "").strip()
    for term in root.iter("dt"):  # <dt>Width</dt><dd>120 cm</dd> → one line
        term.text = "\n" + (term.text or "")
        term.tail = ": " + (term.tail or "").strip()
    for definition in root.iter("dd"):
        definition.tail = "\n" + (definition.tail or "")


def _mark_blocks(root: html.HtmlElement) -> None:
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if el.tag == "br":
            el.tail = "\n" + (el.tail or "")
        elif el.tag in BLOCK_TAGS:
            el.text = "\n" + (el.text or "")
            el.tail = "\n" + (el.tail or "")
        elif el.tag in ("td", "th"):
            el.text = " " + (el.text or "")


def _clean_lines(text: str) -> str:
    lines = (_SPACES.sub(" ", line).strip() for line in text.splitlines())
    joined = "\n".join(line for line in lines if line)
    return _DOUBLE_COLON.sub(":", joined)


def visible_text(source: str, max_chars: int = MAX_CHARS) -> str:
    """The page's readable text, one line per block, at most `max_chars` characters."""
    root = _parse(source)
    if root is None:
        return ""
    etree.strip_elements(root, *DROPPED_TAGS, with_tail=False)
    etree.strip_elements(root, etree.Comment, etree.ProcessingInstruction, with_tail=False)
    body = root.find("body")
    target = body if body is not None else root
    _mark_rows(target)
    _mark_blocks(target)
    return _clean_lines("".join(target.itertext()))[:max_chars]


def html_fragment_text(fragment: str) -> str:
    """Plain text of a description that may contain HTML (Shopify body_html, WooCommerce descriptions)."""
    if "<" not in fragment:
        return _clean_lines(fragment)
    return visible_text(f"<html><body>{fragment}</body></html>")
