"""DEV_FIXTURES mode: store pages served from eval/fixtures/ instead of the network."""

import asyncio
import gzip
import json
from urllib.parse import unquote

import httpx
import pytest

from app.config import load_settings
from app.graph.context import live_context
from app.tools.fixtures import FIXTURE_HEADER, FIXTURES_DIR, FixtureLibrary, NoFixture
from app.tools.safe_fetch import FetchError, safe_fetch

POT = "isurve_enamel_pot_arshia"
POT_URL = json.loads((FIXTURES_DIR / f"{POT}.json").read_text(encoding="utf-8"))["url"] if (FIXTURES_DIR / f"{POT}.json").exists() else ""

needs_pot = pytest.mark.skipif(not POT_URL, reason="pot fixture missing")


@pytest.fixture(scope="module")
def library() -> FixtureLibrary:
    return FixtureLibrary()


@needs_pot
@pytest.mark.parametrize("variant", [
    lambda u: u,
    unquote,  # pasted with the Georgian characters, not percent-encoded
    lambda u: u + "?utm_source=facebook&fbclid=abc",
    lambda u: u + "#reviews",
    lambda u: u.replace("https://isurve.ge", "HTTPS://ISURVE.GE:443"),
])
def test_finds_a_fixture_by_any_form_of_its_url(library, variant):
    assert library.find(variant(POT_URL)) == POT


def test_unknown_url_has_no_fixture(library):
    assert library.find("https://isurve.ge/products/something-else") is None


@needs_pot
def test_fetch_returns_the_saved_page(library):
    result = asyncio.run(library.fetch(unquote(POT_URL)))
    assert result.status == 200
    assert result.url == POT_URL  # the fixture's final URL
    assert result.headers[FIXTURE_HEADER] == POT
    assert "ARSHIA" in result.html


def test_fetch_of_an_unknown_url_never_touches_the_network(library):
    with pytest.raises(NoFixture):
        asyncio.run(library.fetch("https://example.com/"))
    assert issubclass(NoFixture, FetchError)  # so fetch_page falls back to manual entry


def test_skips_metadata_without_a_page(tmp_path):
    (tmp_path / "half.json").write_text(json.dumps({"url": "https://shop.test/a"}), encoding="utf-8")
    (tmp_path / "full.json").write_text(json.dumps({"url": "https://shop.test/b", "final_url": "https://shop.test/b2"}), encoding="utf-8")
    (tmp_path / "full.html.gz").write_bytes(gzip.compress(b"<html></html>"))
    library = FixtureLibrary(tmp_path)
    assert library.names() == ["full"]
    assert library.find("https://shop.test/b2") == "full"
    assert library.find("https://shop.test/a") is None


# --- settings and wiring -------------------------------------------------------

ENV = {
    "ANTHROPIC_API_KEY": "x", "DATABASE_URL": "postgresql://u:p@h/db", "SUPABASE_URL": "https://abc.supabase.co",
    "SUPABASE_SECRET_KEY": "s", "DEMO_ACCESS_CODE": "c", "DAILY_BUDGET_USD": "1",
}


async def _noop(result) -> None:
    pass


def test_dev_fixtures_is_off_by_default():
    settings = load_settings(ENV)
    assert settings.dev_fixtures is False
    assert live_context(httpx.AsyncClient(), settings, _noop).fetch is safe_fetch


@pytest.mark.parametrize("raw", ["1", "true"])
def test_dev_fixtures_on_serves_fixtures(raw):
    settings = load_settings({**ENV, "DEV_FIXTURES": raw})
    assert settings.dev_fixtures is True
    fetch = live_context(httpx.AsyncClient(), settings, _noop).fetch
    assert fetch is not safe_fetch
    with pytest.raises(NoFixture):
        asyncio.run(fetch("https://example.com/"))


@needs_pot
def test_scan_in_fixture_mode_pauses_with_the_pots_diameter(library):
    from langgraph.checkpoint.memory import InMemorySaver

    from app.graph.build import RUN_OPTIONS, compile_graph
    from app.graph.context import ScanContext
    from app.observability.trace import trace_from_custom
    from tests.fakes import FakeWeb

    web = FakeWeb()
    context = ScanContext(fetch=library.fetch, upload_glb=web.upload_glb, save_result=web.save_result)

    async def main():
        graph = compile_graph(InMemorySaver())
        summaries, interrupt = [], None
        start = {"scan_id": "p", "url": unquote(POT_URL), "canonical_url": POT_URL, "research_rounds": 0}
        async for part in graph.astream(start, {"configurable": {"thread_id": "p"}}, context=context, **RUN_OPTIONS):
            if part["type"] == "custom" and (trace := trace_from_custom(part["data"])):
                summaries.append(trace["summary"])
            elif part["type"] == "updates" and "__interrupt__" in part["data"]:
                interrupt = part["data"]["__interrupt__"][0].value
        return summaries, interrupt

    summaries, interrupt = asyncio.run(main())
    assert any(s.startswith("Got ") and s.endswith(f"from fixture {POT} (HTTP 200)") for s in summaries)
    assert interrupt["dims"] == {"shape": "cylinder", "diameter_mm": 200.0}
    assert interrupt["missing"] == ["height_mm"]


def test_platform_api_answer_is_served_from_its_api_json(tmp_path):
    page_url = "https://shop.test/products/desk"
    api_url = "https://shop.test/products/desk.json"
    (tmp_path / "desk.html.gz").write_bytes(gzip.compress(b"<html>desk</html>"))
    (tmp_path / "desk.api.json").write_text('{"product": {"title": "Desk"}}', encoding="utf-8")
    (tmp_path / "desk.json").write_text(json.dumps({"url": page_url, "api_url": api_url}), encoding="utf-8")
    library = FixtureLibrary(tmp_path)
    assert library.names() == ["desk"]
    page = asyncio.run(library.fetch(page_url))
    api = asyncio.run(library.fetch(api_url))
    assert page.html == "<html>desk</html>"
    assert (api.url, json.loads(api.html)) == (api_url, {"product": {"title": "Desk"}})


def test_live_context_reads_with_haiku_only_when_given_claude():
    from app.llm.claude import Claude
    from tests.claude_fakes import FakeAnthropic, tool_call

    settings = load_settings(ENV)
    assert live_context(httpx.AsyncClient(), settings, _noop).extract_with_llm is None
    fake = FakeAnthropic(tool_call({"dimensions": []}))
    extract = live_context(httpx.AsyncClient(), settings, _noop, Claude(fake)).extract_with_llm
    assert extract is not None
    result = asyncio.run(extract("A chair.", 10.0))
    assert result.dimensions == [] and len(fake.requests) == 1
