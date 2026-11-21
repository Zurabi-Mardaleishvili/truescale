"""Sizes per variant: the selected variant's size, or every size with a warning (app/tools/variants.py)."""

import gzip
import json
from pathlib import Path

import pytest

from app.graph.ingest import analyse_page, run_rules
from app.tools.variants import read_variants, selected_size, size_labels
from tests.fakes import FakeWeb, page
from tests.test_graph import scan

FIXTURES = Path(__file__).resolve().parents[2] / "eval" / "fixtures"
FLOYD = FIXTURES / "floyd_bed_frame.html.gz"
FLOYD_URL = "https://floydhome.com/products/the-bed-frame"


def meta(*titles: str, selected: int | None = None) -> str:
    variants = [{"id": 100 + i, "public_title": t, "name": f"Bed - {t}"} for i, t in enumerate(titles)]
    viewed = (f'ShopifyAnalytics.lib.track("Viewed Product",{{"currency":"USD","variantId":{selected},"productId":1}});'
              if selected is not None else "")
    return f'<script>var meta = {json.dumps({"product": {"id": 1, "variants": variants}})};\n{viewed}</script>'


def shop_page(blocks: str, *titles: str, selected: int | None = None) -> str:
    return f"<html><head>{meta(*titles, selected=selected)}</head><body>{blocks}</body></html>"


BLOCKS = (
    "<div data-for='Twin'><h3>Dimensions</h3><p>Overall: 45” W x 86\" L x 7.5” H</p></div>"
    "<div data-for='Queen'><h3>Dimensions</h3><p>Overall: 67” W x 86\" L x 7.5” H</p></div>"
    "<div data-for='King'><h3>Dimensions</h3><p>Overall: 89” W x 86\" L x 7.5” H</p></div>"
)
QUOTES = ['45” W x 86" L x 7.5” H', '67” W x 86" L x 7.5” H', '89” W x 86" L x 7.5” H']
TITLES = ("Twin / Oak", "Queen / Oak", "King / Oak", "Twin / Walnut", "Queen / Walnut", "King / Walnut")


# --- reading variants ---------------------------------------------------------------------------------


def test_read_variants_from_the_analytics_meta():
    v = read_variants(shop_page(BLOCKS, *TITLES, selected=101), "https://shop.test/products/bed")
    assert v is not None and v.selected == ("Queen", "Oak") and v.selected_title == "Queen / Oak"
    assert v.options == (frozenset({"Twin", "Queen", "King"}), frozenset({"Oak", "Walnut"}))


def test_the_variant_in_the_url_wins():
    v = read_variants(shop_page(BLOCKS, *TITLES, selected=101), "https://shop.test/products/bed?variant=102")
    assert v is not None and v.selected == ("King", "Oak")


def test_an_unknown_variant_id_selects_nothing():
    v = read_variants(shop_page(BLOCKS, *TITLES), "https://shop.test/products/bed?variant=999")
    assert v is not None and v.selected is None


@pytest.mark.parametrize("html", [
    "<html>no meta</html>",
    shop_page(BLOCKS, "Default Title"),  # one variant
    "<script>var meta = {broken json};\n</script>",
])
def test_no_variants(html):
    assert read_variants(html, "https://shop.test/products/bed") is None


# --- tying sizes to variants ----------------------------------------------------------------------------


def test_each_size_gets_the_nearest_option_value_before_it():
    v = read_variants(shop_page(BLOCKS, *TITLES, selected=101), "https://shop.test/products/bed")
    assert v is not None
    assert size_labels(v, QUOTES) == ["Twin", "Queen", "King"]
    assert selected_size(v, QUOTES) == 1


def test_the_longest_option_value_wins():
    blocks = BLOCKS.replace("'Queen'", "'Queen + Headboard'")
    v = read_variants(shop_page(blocks, "Twin", "Queen", "Queen + Headboard", "King", selected=102), "https://x.test/p")
    assert v is not None and size_labels(v, QUOTES) == ["Twin", "Queen + Headboard", "King"]
    assert selected_size(v, QUOTES) == 1


@pytest.mark.parametrize(("blocks", "selected"), [
    (BLOCKS, None),                                     # no selected variant
    (BLOCKS.replace("data-for='Queen'", ""), 101),      # a size without a label
    (BLOCKS.replace("'King'", "'Walnut'"), 101),        # labels from two different options
    (BLOCKS.replace("'King'", "'Queen'"), 101),         # two sizes for the selected variant
])
def test_no_certain_match(blocks, selected):
    v = read_variants(shop_page(blocks, *TITLES, selected=selected), "https://shop.test/products/bed")
    assert v is not None and selected_size(v, QUOTES) is None


# --- in the parser --------------------------------------------------------------------------------------


def test_the_parser_uses_the_selected_variants_size():
    html = shop_page(BLOCKS, *TITLES, selected=102)
    selection = run_rules(analyse_page(html, "https://shop.test/products/bed"), None)
    assert selection.mm() == pytest.approx({"width": 2260.6, "length": 2184.4, "height": 190.5})
    assert selection.size_options == []
    assert any("using the one for the selected variant “King / Oak”" in s for _, s in selection.notes)


def test_without_a_match_every_size_is_listed():
    html = shop_page(BLOCKS, *TITLES)
    selection = run_rules(analyse_page(html, "https://shop.test/products/bed"), None)
    assert [o["label"] for o in selection.size_options] == ["Twin", "Queen", "King"]
    assert selection.size_options[2]["dims"] == {"shape": "box", "length_mm": 2260.6, "width_mm": 2184.4, "height_mm": 190.5}
    assert ("warning", "The page lists 3 sizes for different variants and none could be tied to the selected one; "
                       "showing them all") in selection.notes


def test_pages_without_variants_keep_the_old_behaviour():
    html = f"<html><body>{BLOCKS}</body></html>"
    selection = run_rules(analyse_page(html, "https://shop.test/products/bed"), None)
    assert selection.size_options == [] and selection.mm()["width"] == pytest.approx(1143.0)


# --- regression: floyd_bed_frame -------------------------------------------------------------------------


def floyd_html() -> str:
    return gzip.decompress(FLOYD.read_bytes()).decode("utf-8")


@pytest.mark.skipif(not FLOYD.exists(), reason="fixture missing")
def test_floyd_bed_frame_reads_the_selected_full_queen_with_headboard():
    """The page lists five sizes (Twin, Full/Queen, Full/Queen + Headboard, King, King + Headboard);
    the selected variant is Full/Queen + Headboard: 67” W x 86" D x 31.5” H (eval/fixtures/expected.yaml)."""
    web = FakeWeb([page(floyd_html(), url=FLOYD_URL)])
    first, _, _ = scan(web)
    assert first.interrupt is not None
    assert first.interrupt["dims"] == {"shape": "box", "length_mm": 1701.8, "width_mm": 2184.4, "height_mm": 800.1}
    assert first.interrupt["confidence"] == pytest.approx(0.8) and first.interrupt["size_options"] == []
    assert any("“Full/Queen + Headboard / Walnut / Black”" in s for s in first.summaries("decision"))


@pytest.mark.skipif(not FLOYD.exists(), reason="fixture missing")
def test_floyd_bed_frame_without_a_selected_variant_lists_every_size_with_a_warning():
    html = floyd_html().replace('"Viewed Product"', '"Viewed Something Else"')
    web = FakeWeb([page(html, url=FLOYD_URL)])
    first, _, _ = scan(web)
    assert first.interrupt is not None
    options = first.interrupt["size_options"]
    assert [o["label"] for o in options] == ["Twin", "Full/Queen", "Full/Queen + Headboard", "King", "King + Headboard"]
    assert first.interrupt["confidence"] == pytest.approx(0.5)  # 0.80 − 0.30
    assert any(s.startswith("Several sizes: the page lists 5 sizes") for s in first.summaries("warning"))
