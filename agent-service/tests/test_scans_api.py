"""The scan API through the real app, with the graph on an in-memory checkpointer
and the network and database faked (no lifespan connections)."""

import asyncio
import importlib
import json
import time
from datetime import UTC, datetime, timedelta
from collections.abc import Iterator
from contextlib import ExitStack, asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from starlette.requests import Request

from app.api.runs import STALE_SUMMARY, ScanService, fail_stale_scans
from app.budget.daily import BUDGET_SUMMARIES, DailyBudget
from app.graph import retry
from app.graph.build import compile_graph
from app.graph.context import ScanContext
from app.model3d.jobs import ModelJobs
from app.model3d.providers.base import QUOTA, ProviderError
from app.observability.trace import TraceSink
from app.safety.ratelimit import client_address, limiter
from app.storage.supabase import StorageError
from tests.fakes import PRODUCT_URL, FakeWeb, MemoryStore, page, product_page
from tests.model_fakes import FakeFiles, FakeProvider
from tests.model_fakes import fetch as fetch_photo

CODE = "test-code"
HEADERS = {"x-access-code": CODE}
FAKE_ENV = {
    "ANTHROPIC_API_KEY": "x",
    "DATABASE_URL": "postgresql://u:p@127.0.0.1:1/db",
    "SUPABASE_URL": "https://abc.supabase.co",
    "SUPABASE_SECRET_KEY": "sb_secret_x",
    "DEMO_ACCESS_CODE": CODE,
    "DAILY_BUDGET_USD": "1",
}
BOX_DIMS = {"length_mm": 600.0, "width_mm": 425.0, "height_mm": 1700.0}


class Api:
    def __init__(self, client: TestClient, store: MemoryStore, web: FakeWeb) -> None:
        self.client, self.store, self.web = client, store, web

    def scan(self, url: str = PRODUCT_URL, headers: dict[str, str] = HEADERS, rescan: bool | None = None) -> Any:
        body: dict[str, Any] = {"url": url} if rescan is None else {"url": url, "rescan": rescan}
        return self.client.post("/scans", json=body, headers=headers)

    def confirm(self, scan_id: str, body: dict[str, Any] | None = None, headers: dict[str, str] = HEADERS) -> Any:
        body = body or {"shape": "box", "dims": BOX_DIMS}
        return self.client.post(f"/scans/{scan_id}/confirm", json=body, headers=headers)


def lines(response) -> list[dict[str, Any]]:
    return [json.loads(line) for line in response.text.splitlines()]


@pytest.fixture
def make_api(monkeypatch) -> Iterator[Any]:
    """make_api(web=None) → Api running on a fresh app."""
    for name, value in FAKE_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(retry, "BASE_DELAY_S", 0.0)
    limiter.reset()
    stack = ExitStack()

    def make(web: FakeWeb | None = None, budget_usd: float | None = None, models: FakeProvider | None = None) -> Api:
        web = web or FakeWeb()
        store = MemoryStore(web)
        main = importlib.reload(importlib.import_module("app.main"))

        @asynccontextmanager
        async def fake_lifespan(app):
            sink = TraceSink(store.save_trace_events)
            sink.start()
            context = ScanContext(
                fetch=web.fetch, upload_glb=web.upload_glb, save_result=store.save_published,
                extract_with_llm=web.extract_with_llm, find_confirmation=store.confirmation_by_identifier,
            )
            budget = None if budget_usd is None else DailyBudget(budget_usd, store.add_daily_usage)
            scans = ScanService(
                graph=compile_graph(InMemorySaver()), context=context, store=store, sink=sink, budget=budget
            )
            if models is not None:  # ENABLE_AUTO_3D on, with a fake provider and storage
                scans.models = ModelJobs(
                    store=store, files=FakeFiles(), provider=models, sink=sink, load_job=scans.model_job,
                    fetch=fetch_photo, photo_client=httpx.AsyncClient,
                )
            app.state.scans = scans
            yield
            await scans.runs.shutdown()
            if scans.models is not None:
                await scans.models.shutdown()
            await sink.close()

        main.app.router.lifespan_context = fake_lifespan
        client = stack.enter_context(TestClient(main.app))
        return Api(client, store, web)

    yield make
    stack.close()
    limiter.reset()


@pytest.fixture
def api(make_api) -> Api:
    return make_api()


# --- POST /scans -------------------------------------------------------------


def test_scan_streams_ndjson_until_confirmation(api):
    response = api.scan()
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    events = lines(response)

    first, last = events[0], events[-1]
    assert first == {"type": "scan", "scan_id": "scan1", "status": "running"}
    assert last["type"] == "awaiting_confirmation"
    assert last["dims"] == {"shape": "box", **BOX_DIMS}
    assert last["missing"] == []
    assert last["confidence"] == pytest.approx(0.9)
    assert {e["axis"] for e in last["evidence"]} == {"width", "depth", "height"}

    traces = [e for e in events if e["type"] == "trace"]
    assert [t["seq"] for t in traces] == list(range(len(traces)))
    assert all(t["scan_id"] == "scan1" and t["ts"].endswith("Z") for t in traces)
    assert traces[0]["node"] == "fetch_page" and traces[0]["kind"] == "node_start"
    assert traces[-1]["summary"] == "Waiting for you to confirm the dimensions"


def test_scan_row_is_created_with_the_canonical_url(api):
    api.scan()
    scan = api.store.scans["scan1"]
    assert scan["url"] == PRODUCT_URL
    assert scan["canonical_url"] == "https://shop.test/products/wardrobe"
    assert scan["domain"] == "shop.test"
    assert scan["status"] == "awaiting_confirmation"
    assert scan["dims"]["shape"] == "box"


def test_trace_events_are_saved(api):
    traces = [e for e in lines(api.scan()) if e["type"] == "trace"]
    saved = [e["seq"] for e in api.client.get("/scans/scan1").json()["trace"]]
    assert saved == [t["seq"] for t in traces]


def test_scan_without_dims_still_reaches_confirmation(make_api):
    api = make_api(FakeWeb([page("forbidden", status=403)]))
    last = lines(api.scan())[-1]
    assert last["type"] == "awaiting_confirmation"
    assert last["dims"] is None and last["missing"] == ["shape"] and last["evidence"] == []
    assert api.web.fetched == [PRODUCT_URL]


def test_partial_dims_reach_the_confirm_form(make_api):
    api = make_api(FakeWeb([page(product_page(diameter=20))]))
    last = lines(api.scan())[-1]
    assert last["dims"] == {"shape": "cylinder", "diameter_mm": 200.0}
    assert last["missing"] == ["height_mm"]
    assert api.store.scans["scan1"]["dims"] == {"shape": "cylinder", "diameter_mm": 200.0}
    body = api.client.get("/scans/scan1").json()
    assert body["dims"] == {"shape": "cylinder", "diameter_mm": 200.0} and body["missing"] == ["height_mm"]
    done = lines(api.confirm("scan1", {"shape": "cylinder", "dims": {"diameter_mm": 200, "height_mm": 110}}))[-1]
    assert done["type"] == "done"


@pytest.mark.parametrize("headers", [{}, {"x-access-code": "wrong"}])
def test_scan_needs_the_access_code(api, headers):
    assert api.scan(headers=headers).status_code == 403
    assert api.store.scans == {} and api.web.fetched == []


@pytest.mark.parametrize("url", ["ftp://shop.test/x", "shop.test/product", "javascript:alert(1)", "https://user:pw@shop.test/", "http://"])
def test_scan_rejects_non_http_urls(api, url):
    response = api.scan(url=url)
    assert response.status_code == 400
    assert api.store.scans == {}


@pytest.mark.parametrize("body", [{}, {"url": ""}, {"url": "https://x.test/" + "a" * 3000}])
def test_scan_validates_the_body(api, body):
    assert api.client.post("/scans", json=body, headers=HEADERS).status_code == 422


# --- POST /scans/{id}/confirm ------------------------------------------------


def test_confirm_streams_until_done(api):
    first_run = lines(api.scan())
    response = api.confirm("scan1")
    assert response.status_code == 200
    events = lines(response)
    assert events[0]["type"] == "scan"
    assert events[-1] == {
        "type": "done",
        "scan_id": "scan1",
        "fitbox_url": "https://storage.test/fitboxes/scan1.glb",
        "result_path": "/r/scan1",
    }
    # The resumed run numbers its events after the first run's.
    first_seqs = [e["seq"] for e in first_run if e["type"] == "trace"]
    second_seqs = [e["seq"] for e in events if e["type"] == "trace"]
    assert second_seqs[0] == first_seqs[-1] + 1
    assert second_seqs == list(range(second_seqs[0], second_seqs[0] + len(second_seqs)))

    scan = api.store.scans["scan1"]
    assert scan["status"] == "done"
    assert scan["confirmed"] == {"shape": "box", **BOX_DIMS}
    assert api.web.published[0]["source_method"] == "json-ld"


def test_confirm_with_typed_cylinder(make_api):
    api = make_api(FakeWeb([page("<html></html>")]))
    api.scan()
    body = {"shape": "cylinder", "dims": {"diameter_mm": 305, "height_mm": 76}}
    assert lines(api.confirm("scan1", body))[-1]["type"] == "done"
    assert api.web.published[0]["confirmed"] == {"shape": "cylinder", "diameter_mm": 305.0, "height_mm": 76.0}
    assert api.web.published[0]["source_method"] == "user"


def test_confirm_twice_is_a_conflict(api):
    api.scan()
    assert api.confirm("scan1").status_code == 200
    assert api.confirm("scan1").status_code == 409
    assert len(api.web.uploads) == 1


def test_confirm_unknown_scan_is_404(api):
    assert api.confirm("nope").status_code == 404


def test_confirm_needs_the_access_code(api):
    api.scan()
    assert api.confirm("scan1", headers={"x-access-code": "wrong"}).status_code == 403
    assert api.store.scans["scan1"]["status"] == "awaiting_confirmation"


@pytest.mark.parametrize("body", [
    {"shape": "box", "dims": {"diameter_mm": 300, "height_mm": 70}},
    {"shape": "cylinder", "dims": BOX_DIMS},
    {"shape": "box", "dims": {**BOX_DIMS, "width_mm": 0}},
    {"shape": "box", "dims": {**BOX_DIMS, "height_mm": 60_000}},
    {"shape": "box", "dims": {**BOX_DIMS, "depth_mm": 3}},
    {"shape": "cone", "dims": {"height_mm": 1}},
    {"shape": "box"},
])
def test_confirm_validates_dims(api, body):
    api.scan()
    assert api.confirm("scan1", body).status_code == 422
    assert api.store.scans["scan1"]["status"] == "awaiting_confirmation"


def test_failed_publish_ends_with_an_error_line(make_api):
    api = make_api(FakeWeb(upload_errors=[StorageError("HTTP 400: bucket not found", status=400)]))
    api.scan()
    events = lines(api.confirm("scan1"))
    assert events[-1]["type"] == "error"
    assert "bucket" not in events[-1]["message"]  # internals stay in the log
    assert any(e["type"] == "trace" and e["kind"] == "error" and e["node"] == "publish" for e in events)
    assert api.store.scans["scan1"]["status"] == "failed"


# --- GET /scans/{id} ---------------------------------------------------------


VIEW_KEYS = {
    "scan_id", "status", "name", "domain", "dims", "confirmed", "missing", "confidence", "confidence_level", "size_options", "recalled",
    "fitbox_url", "model_url", "model_status", "model_error", "evidence", "images", "trace",
}


def test_get_scan_while_awaiting(api):
    api.scan()
    body = api.client.get("/scans/scan1").json()  # no access code: the result page opens on phones
    assert body.keys() == VIEW_KEYS
    assert body["status"] == "awaiting_confirmation" and body["confirmed"] is False
    assert body["dims"]["shape"] == "box"
    assert body["name"] == "Wardrobe W-100" and body["domain"] == "shop.test"
    assert {e["axis"] for e in body["evidence"]} == {"width", "depth", "height"}
    assert body["images"] == ["https://shop.test/img/w100.jpg"]
    assert body["trace"][0]["kind"] == "node_start"


def test_get_scan_when_done(api):
    api.scan()
    api.confirm("scan1", {"shape": "box", "dims": {**BOX_DIMS, "height_mm": 1800}})
    body = api.client.get("/scans/scan1").json()
    assert body.keys() == VIEW_KEYS
    assert body["status"] == "done" and body["confirmed"] is True
    assert body["dims"] == {"shape": "box", **BOX_DIMS, "height_mm": 1800.0}  # what the user confirmed
    assert body["missing"] == []
    assert body["fitbox_url"] == "https://storage.test/fitboxes/scan1.glb"
    assert [e["seq"] for e in body["trace"]] == list(range(len(body["trace"])))
    assert body["trace"][-1]["node"] == "publish"


def test_get_scan_leaves_out_private_fields(api):
    api.scan()
    body = api.client.get("/scans/scan1").json()
    text = json.dumps(body)
    assert "utm_source" not in text  # the pasted URL (with its parameters) is never returned
    assert "Acme" not in text and "W-100" in body["name"]  # identity stays private; the name is shown
    for event in body["trace"]:
        assert event.keys() <= {"seq", "ts", "node", "kind", "summary", "duration_ms"}


def test_get_scan_is_rate_limited(api):
    api.scan()
    statuses = [api.client.get("/scans/scan1").status_code for _ in range(61)]
    assert statuses[:60] == [200] * 60 and statuses[60] == 429


@pytest.mark.parametrize("scan_id", ["missing", "bad id!"])
def test_get_unknown_scan(api, scan_id):
    assert api.client.get(f"/scans/{scan_id}").status_code in (404, 422)


def test_fitbox_test_endpoint_is_gone(api):
    response = api.client.post("/fitbox", json={"shape": "box"}, headers=HEADERS)
    assert response.status_code == 404


# --- rate limiting -----------------------------------------------------------


def test_scans_are_rate_limited_per_forwarded_address(api):
    alice = {**HEADERS, "x-forwarded-for": "203.0.113.7"}
    statuses = [api.scan(headers=alice).status_code for _ in range(11)]
    assert statuses[:10] == [200] * 10 and statuses[10] == 429
    bob = {**HEADERS, "x-forwarded-for": "198.51.100.9"}
    assert api.scan(headers=bob).status_code == 200


def test_spoofed_forwarded_for_cannot_dodge_the_limit(api):
    # The client writes its own X-Forwarded-For; ngrok appends the real address last.
    statuses = [
        api.scan(headers={**HEADERS, "x-forwarded-for": f"10.9.8.{i}, 203.0.113.7"}).status_code
        for i in range(11)
    ]
    assert statuses[:10] == [200] * 10 and statuses[10] == 429


def test_wrong_codes_count_toward_the_limit(api):
    guesser = {"x-access-code": "guess", "x-forwarded-for": "203.0.113.8"}
    statuses = [api.scan(headers=guesser).status_code for _ in range(11)]
    assert statuses[:10] == [403] * 10 and statuses[10] == 429


def _request(headers: dict[str, str], client: tuple[str, int] | None = ("127.0.0.1", 5000)) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw, "client": client})


@pytest.mark.parametrize("headers,expected", [
    ({"X-Forwarded-For": "203.0.113.7"}, "203.0.113.7"),
    ({"X-Forwarded-For": "1.2.3.4, 203.0.113.7"}, "203.0.113.7"),  # spoofed first entry is ignored
    ({"X-Forwarded-For": " 10.0.0.1 , 203.0.113.7 "}, "203.0.113.7"),
    ({"X-Forwarded-For": "2001:db8::1"}, "2001:db8::1"),
    ({"X-Forwarded-For": "203.0.113.7, not-an-ip"}, "127.0.0.1"),
    ({}, "127.0.0.1"),
])
def test_client_address(headers, expected):
    assert client_address(_request(headers)) == expected


def test_client_address_without_a_peer():
    assert client_address(_request({}, client=None)) == "unknown"


# --- startup: stale scans ------------------------------------------------------


def _store_with(status: str, idle_minutes: float, scan_id: str = "old") -> MemoryStore:
    store = MemoryStore()
    store.scans[scan_id] = {"id": scan_id, "status": status, "created_at": datetime.now(UTC) - timedelta(minutes=idle_minutes)}
    return store


def test_running_scans_idle_for_10_minutes_are_failed_with_a_trace_event():
    store = _store_with("running", idle_minutes=11)
    store.events[("old", 0)] = {
        "scan_id": "old", "seq": 0, "ts": datetime.now(UTC) - timedelta(minutes=11),
        "node": "fetch_page", "kind": "node_start", "summary": "x",
    }
    assert asyncio.run(fail_stale_scans(store)) == ["old"]
    assert store.scans["old"]["status"] == "failed"
    event = store.events[("old", 1)]
    assert (event["node"], event["kind"], event["summary"]) == ("backend", "error", STALE_SUMMARY)


@pytest.mark.parametrize("status,idle", [("running", 5), ("awaiting_confirmation", 60), ("done", 60)])
def test_other_scans_are_left_alone(status, idle):
    store = _store_with(status, idle_minutes=idle)
    assert asyncio.run(fail_stale_scans(store)) == []
    assert store.scans["old"]["status"] == status


def test_recent_activity_keeps_an_old_scan_alive():
    store = _store_with("running", idle_minutes=30)  # created long ago, confirmed a minute ago
    store.events[("old", 0)] = {
        "scan_id": "old", "seq": 0, "ts": datetime.now(UTC) - timedelta(minutes=1),
        "node": "build_fitbox", "kind": "node_start", "summary": "x",
    }
    assert asyncio.run(fail_stale_scans(store)) == []


def test_cleanup_errors_never_stop_startup():
    class Broken(MemoryStore):
        async def fail_stale_scans(self, idle_s, summary):
            raise ConnectionError("database away")

    assert asyncio.run(fail_stale_scans(Broken())) == []


# --- Claude usage and the daily budget ----------------------------------------------------


NO_DIMS_PAGE = "<html><body><p>A lovely chair in oak.</p></body></html>"


def test_ai_usage_is_saved_on_the_scan_and_in_its_trace(make_api):
    api = make_api(FakeWeb([page(NO_DIMS_PAGE)]), budget_usd=1.0)
    events = lines(api.scan())
    assert events[-1]["type"] == "awaiting_confirmation"
    assert api.web.llm_calls == ["A lovely chair in oak."]
    usage = api.store.scans["scan1"]["usage"]
    assert (usage["input_tokens"], usage["output_tokens"]) == (900, 120)
    costed = [e for e in events if e["type"] == "trace" and "cost_usd_estimate" in e]
    assert len(costed) == 1 and costed[0]["input_tokens"] == 900
    assert sum(e["cost_usd_estimate"] for e in costed) == pytest.approx(usage["cost_usd"])
    assert api.store.daily[datetime.now(UTC).date()]["scans"] == 1


def test_scan_over_the_daily_budget_takes_the_deterministic_path(make_api):
    api = make_api(FakeWeb([page(NO_DIMS_PAGE)]), budget_usd=0.0)
    events = lines(api.scan())
    traces = [e for e in events if e["type"] == "trace"]
    assert (traces[0]["node"], traces[0]["kind"], traces[0]["summary"]) == ("budget", "decision", BUDGET_SUMMARIES["spent"])
    assert "Skipping the AI page reader: today's AI budget is used up" in [t["summary"] for t in traces]
    assert api.web.llm_calls == []
    assert events[-1]["type"] == "awaiting_confirmation"
    assert api.store.scans["scan1"]["usage"] is None


def test_budget_notice_shows_even_when_no_ai_step_is_needed(make_api):
    api = make_api(budget_usd=0.0)  # JSON-LD has the dims: no AI step to skip
    events = lines(api.scan())
    traces = [e for e in events if e["type"] == "trace"]
    assert traces[0]["node"] == "budget"
    assert not any("AI page reader" in t["summary"] for t in traces)
    assert events[-1]["dims"] == {"shape": "box", **BOX_DIMS}


def test_budget_check_failure_means_no_ai(make_api):
    api = make_api(FakeWeb([page(NO_DIMS_PAGE)]), budget_usd=1.0)
    api.store.daily_error = OSError("database down")
    events = lines(api.scan())
    assert any(e.get("summary") == BUDGET_SUMMARIES["unavailable"] for e in events)
    assert api.web.llm_calls == []


# --- confirmed results (plan 4) --------------------------------------------------------------


def scan_and_confirm(api: Api, url: str = PRODUCT_URL) -> str:
    scan_id = lines(api.scan(url))[0]["scan_id"]
    assert lines(api.confirm(scan_id))[-1]["type"] == "done"
    return scan_id


def recall_traces(events: list[dict[str, Any]]) -> list[str]:
    return [e["summary"] for e in events if e["type"] == "trace" and e["node"] == "recall"]


def test_same_url_reuses_the_confirmed_result_without_fetching(api):
    scan_and_confirm(api)
    api.web.fetched.clear()
    events = lines(api.scan("https://shop.test/products/wardrobe?utm_source=newsletter"))  # same canonical URL
    assert api.web.fetched == []
    (found,) = recall_traces(events)
    assert found.startswith("Found a confirmed result from ") and "(this page): 600 × 425 × 1700 mm (box)" in found
    last = events[-1]
    assert last["type"] == "awaiting_confirmation"
    assert last["dims"] == {"shape": "box", **BOX_DIMS}
    assert last["confidence"] == pytest.approx(0.95) and last["confidence_level"] == "high"
    assert last["recalled"]["match"] == "url" and last["name"] == "Wardrobe W-100"
    view = api.client.get(f"/scans/{last['scan_id']}").json()
    assert view["recalled"]["match"] == "url" and view["confidence_level"] == "high"
    # Confirming it again stores another confirmation, with the original source.
    assert lines(api.confirm(last["scan_id"]))[-1]["type"] == "done"
    assert api.web.published[-1]["source_method"] == "json-ld"
    assert len(api.store.confirmations) == 2


def test_same_identifier_on_another_page_reuses_the_confirmed_result(make_api):
    other = "https://other.test/p/acme-wardrobe-w100"
    web = FakeWeb([page(product_page(width=60, depth=42.5, height=170)),
                   page(product_page(name="Acme W-100 garderobi", width=61, depth=43, height=171), url=other)])
    api = make_api(web)
    scan_and_confirm(api)
    events = lines(api.scan(other))
    assert api.web.fetched[-1] == other  # the page is read: its identity names the model
    summaries = recall_traces(events)
    assert any(s.startswith("Found a confirmed result from ") and "(the same model number, W-100)" in s for s in summaries)
    last = events[-1]
    assert last["dims"] == {"shape": "box", **BOX_DIMS}  # the confirmed size, not the page's 610 × 430 × 1710
    assert last["confidence"] == pytest.approx(0.95)  # within 2% of the page's own size: no warning
    assert last["recalled"]["match"] == "identifier" and last["name"] == "Acme W-100 garderobi"


def test_rescan_skips_confirmed_results(api):
    scan_and_confirm(api)
    api.web.fetched.clear()
    events = lines(api.scan(rescan=True))
    assert api.web.fetched == [PRODUCT_URL]
    assert recall_traces(events) == ["Rescan: measuring again without saved results"]
    last = events[-1]
    assert last["recalled"] is None and last["confidence"] == pytest.approx(0.9)


def test_a_failed_url_lookup_measures_as_usual(api):
    api.store.lookup_error = OSError("database unreachable")
    events = lines(api.scan())
    assert api.web.fetched == [PRODUCT_URL]
    assert events[-1]["type"] == "awaiting_confirmation" and events[-1]["recalled"] is None


# --- the automatic 3D model (ENABLE_AUTO_3D) ------------------------------------------


def wait_for_model(api, scan_id: str, timeout_s: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        body = api.client.get(f"/scans/{scan_id}").json()
        if body["model_status"] not in ("queued", "generating"):
            return body
        time.sleep(0.05)
    raise AssertionError("the 3D model job didn't finish")


def test_without_auto_3d_there_is_no_model_status(api):
    api.scan()
    api.confirm("scan1")
    body = api.client.get("/scans/scan1").json()
    assert body["model_status"] is None and body["model_error"] is None and body["model_url"] is None


def test_confirm_queues_the_3d_model_before_done(make_api):
    api = make_api(models=FakeProvider(extents=(0.6, 1.7, 0.425)))  # shaped like the wardrobe
    api.scan()
    events = lines(api.confirm("scan1"))
    assert events[-1]["type"] == "done"
    first_model_update = api.store.model_updates[0]
    assert first_model_update == ("scan1", {"model_status": "queued", "model_error": None})
    body = wait_for_model(api, "scan1")
    assert body["model_status"] == "ready", (body["model_error"], [e["summary"] for e in body["trace"][-4:]])
    assert body["model_url"] == "https://storage.test/models/scan1.glb"
    assert body["fitbox_url"] == "https://storage.test/fitboxes/scan1.glb"
    model_events = [e for e in body["trace"] if e["node"] == "model3d"]
    assert model_events and model_events[-1]["kind"] == "node_end"
    seqs = [e["seq"] for e in body["trace"]]
    assert seqs == list(range(len(seqs))), "the model's events continue the scan's numbering"


def test_a_failed_3d_model_keeps_the_fit_box(make_api):
    api = make_api(models=FakeProvider(error=ProviderError(QUOTA)))
    api.scan()
    api.confirm("scan1")
    body = wait_for_model(api, "scan1")
    assert (body["model_status"], body["model_error"]) == ("failed", QUOTA)
    assert body["status"] == "done" and body["fitbox_url"] and body["model_url"] is None


# --- replay mode (app/demo/replay.py) ----------------------------------------------------------


REPLAY = {**HEADERS, "x-demo-replay": "1"}


def use_recordings(api: Api, tmp_path, only: bool = False) -> None:
    """Point the app at a recordings directory holding one recording of PRODUCT_URL."""
    from app.demo.replay import ReplayLibrary
    from tests.test_replay import recording_json, write

    write(tmp_path, recording_json(slug="product", url=PRODUCT_URL))
    api.client.app.state.replays = ReplayLibrary(tmp_path, only=only)
    if only:
        api.client.app.state.scans = None  # what the lifespan sets with DEMO_REPLAY_ONLY


def test_replay_streams_the_recording_without_running_the_graph(api, tmp_path):
    use_recordings(api, tmp_path)
    out = lines(api.scan(headers=REPLAY))
    assert [line["type"] for line in out] == ["scan", "trace", "awaiting_confirmation"]
    assert {line["scan_id"] for line in out} == {"demo-product"}
    assert api.web.fetched == [] and api.store.scans == {}  # no fetch, no scan row


def test_replay_confirm_and_result_come_from_the_recording(api, tmp_path):
    use_recordings(api, tmp_path)
    out = lines(api.confirm("demo-product"))
    assert out[-1] == {
        "type": "done", "scan_id": "demo-product", "result_path": "/r/demo-product",
        "fitbox_url": "https://abc.supabase.co/storage/v1/object/public/fitboxes/abc123.glb",
    }
    view = api.client.get("/scans/demo-product").json()
    assert (view["scan_id"], view["status"], view["demo_slug"]) == ("demo-product", "done", "product")


def test_replay_still_needs_the_access_code(api, tmp_path):
    use_recordings(api, tmp_path)
    assert api.scan(headers={"x-demo-replay": "1"}).status_code == 403
    assert api.confirm("demo-product", headers={}).status_code == 403


def test_without_the_header_a_demo_url_runs_the_graph(api, tmp_path):
    use_recordings(api, tmp_path)
    out = lines(api.scan())
    assert not out[0]["scan_id"].startswith("demo-")
    assert out[-1]["type"] == "awaiting_confirmation"


def test_with_the_header_an_unrecorded_url_runs_the_graph(api, tmp_path):
    use_recordings(api, tmp_path)
    out = lines(api.scan("https://store.example/other", headers=REPLAY))
    assert not out[0]["scan_id"].startswith("demo-")


def test_replay_only_mode_replays_without_the_header(api, tmp_path):
    use_recordings(api, tmp_path, only=True)
    out = lines(api.scan())
    assert out[0]["scan_id"] == "demo-product"
    assert api.client.get("/scans/demo-product").status_code == 200


def test_replay_only_mode_answers_other_scans_with_503(api, tmp_path):
    use_recordings(api, tmp_path, only=True)
    assert api.scan("https://store.example/other").status_code == 503
    assert api.confirm("abc123").status_code == 503
    response = api.client.get("/scans/abc123")
    assert response.status_code == 503 and "demo" in response.json()["detail"]
