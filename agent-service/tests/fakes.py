"""In-memory stand-ins for the network and the database, shared by graph and API tests."""

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

from app.budget.daily import DailyDelta
from app.budget.scan import ScanUsage
from app.db.queries import TraceEvent
from app.graph.context import PublishedScan, ScanContext
from app.llm.client import CallUsage
from app.llm.extract import Extraction, LlmEvent
from app.llm.research import Research, ResearchRequest
from app.rag.confirmations import PastConfirmation, complete_dims
from app.rag.norms import UNKNOWN, Classification
from app.verify.judge import PackedQuestion, VariantQuestion, Verdict
from app.verify.rules import CategoryNorm
from app.tools.browser import RenderResult
from app.tools.jsonld import Dimension
from app.tools.safe_fetch import FetchResult

PRODUCT_URL = "https://shop.test/products/wardrobe?utm_source=x"
CLASSIFY_USAGE = CallUsage("gpt-6-luna", input_tokens=40, output_tokens=12, cache_read_tokens=2500,
                           cost_usd=0.0004, duration_ms=500)


class FakeNorms:
    """The category classifier stand-in: always answers `answer`; records the titles it was given."""

    def __init__(self, *norms: CategoryNorm, answer: str = UNKNOWN, reason: str = "",
                 usage: CallUsage | None = CLASSIFY_USAGE) -> None:
        self.norms = {n.id: n for n in norms}
        self.answer, self.reason, self.usage = answer, reason, usage
        self.titles: list[str] = []

    def get(self, category_id: str | None) -> CategoryNorm | None:
        return self.norms.get(category_id) if category_id else None

    async def classify(self, title: str, timeout_s: float) -> Classification:
        self.titles.append(title)
        return Classification(self.answer, self.reason, self.usage)


def quantity(value: float, unit_code: str = "CMT") -> dict[str, Any]:
    return {"@type": "QuantitativeValue", "value": value, "unitCode": unit_code}


def product_page(name: str = "Wardrobe W-100", **dims_cm: float) -> str:
    """A page whose JSON-LD Product has the given dimensions in centimetres."""
    product: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": name,
        "brand": {"@type": "Brand", "name": "Acme"},
        "mpn": "W-100",
        "image": "https://shop.test/img/w100.jpg",
    }
    product.update({axis: quantity(value) for axis, value in dims_cm.items()})
    return (
        "<html><head><script type='application/ld+json'>"
        + json.dumps(product)
        + "</script></head><body>ok</body></html>"
    )


def page(html: str, status: int = 200, url: str = PRODUCT_URL) -> FetchResult:
    return FetchResult(url=url, status=status, headers={}, html=html)


def rendered(html: str, status: int | None = 200, url: str = PRODUCT_URL, expanded: int = 0) -> RenderResult:
    return RenderResult(url=url, status=status, html=html, text="", expanded=expanded, network_idle=True, duration_ms=1200)


class FakeWeb:
    """Scripted fetch and upload results; records every call."""

    def __init__(
        self,
        fetches: Sequence[FetchResult | Exception] = (),
        upload_errors: Sequence[Exception] = (),
        renders: Sequence[RenderResult | Exception] | None = None,  # None: the browser is off
    ) -> None:
        self._fetches = list(fetches) or [page(product_page(width=60, depth=42.5, height=170))]
        self._upload_errors = list(upload_errors)
        self.fetched: list[str] = []
        self.uploads: list[tuple[str, bytes]] = []
        self.published: list[PublishedScan] = []
        self.save_error: Exception | None = None
        self.llm_dims: list[Dimension] = []  # what the Luna stand-in returns
        self.llm_calls: list[str] = []
        self.llm_timeouts: list[float] = []
        self.llm_usage = CallUsage("gpt-6-luna", input_tokens=900, output_tokens=120, cost_usd=0.00015, duration_ms=800)
        self._renders = list(renders) if renders is not None else None
        self.rendered: list[str] = []
        # The research agent stand-in: None means switched off (no LLM); else called with the request.
        self.research_result: Callable[[ResearchRequest], Research] | None = None
        self.research_requests: list[ResearchRequest] = []
        self.research_events: list[LlmEvent] = []  # what the stand-in reports while it "runs"
        # The verifier's judge stand-in: None means no judge; answers are popped per question kind.
        self.judge_answers: dict[str, list[Verdict]] | None = None
        self.judge_questions: list[PackedQuestion | VariantQuestion] = []
        self.norms: FakeNorms | None = None  # category norms: None means no catalog (not checked)
        # Past confirmations the identifier lookup searches (newest last); None: no lookup in the context.
        self.past: list[PastConfirmation] | None = None
        self.lookups: list[list[str]] = []

    async def fetch(self, url: str) -> FetchResult:
        self.fetched.append(url)
        result = self._fetches.pop(0) if len(self._fetches) > 1 else self._fetches[0]
        if isinstance(result, Exception):
            raise result
        return result

    async def upload_glb(self, path: str, data: bytes) -> str:
        self.uploads.append((path, data))
        if self._upload_errors:
            raise self._upload_errors.pop(0)
        return f"https://storage.test/fitboxes/{path}"

    async def save_result(self, result: PublishedScan) -> None:
        if self.save_error:
            raise self.save_error
        self.published.append(result)

    async def render(self, url: str) -> RenderResult:
        self.rendered.append(url)
        assert self._renders, "no render scripted"
        result = self._renders.pop(0) if len(self._renders) > 1 else self._renders[0]
        if isinstance(result, Exception):
            raise result
        return result

    async def extract_with_llm(self, text: str, timeout_s: float) -> Extraction:
        """One Luna call's worth of usage and a tool_result event, like the real extractor."""
        self.llm_calls.append(text)
        self.llm_timeouts.append(timeout_s)
        summary = f"AI page reader (Luna) found {len(self.llm_dims)} dimension values in the page text"
        return Extraction(list(self.llm_dims), [self.llm_usage], [LlmEvent("tool_result", summary, self.llm_usage)])

    async def research(self, request: ResearchRequest, on_event: Callable[[LlmEvent], None]) -> Research:
        assert self.research_result is not None
        self.research_requests.append(request)
        for event in self.research_events:
            on_event(event)
        return self.research_result(request)

    async def packed(self, question: PackedQuestion, timeout_s: float) -> Verdict:
        self.judge_questions.append(question)
        return (self.judge_answers or {}).get("packed", [Verdict("unclear", "no answer scripted")]).pop(0)

    async def same_variant(self, question: VariantQuestion, timeout_s: float) -> Verdict:
        self.judge_questions.append(question)
        return (self.judge_answers or {}).get("variant", [Verdict("unclear", "no answer scripted")]).pop(0)

    async def find_confirmation(self, identifiers: Sequence[str]) -> PastConfirmation | None:
        self.lookups.append(list(identifiers))
        return latest(self.past or [], lambda p: (p.identifier or "").upper() in identifiers)

    def context(self) -> ScanContext:
        return ScanContext(
            fetch=self.fetch, upload_glb=self.upload_glb, save_result=self.save_result,
            extract_with_llm=self.extract_with_llm,
            render=self.render if self._renders is not None else None,
            research=self.research if self.research_result is not None else None,
            judge=self if self.judge_answers is not None else None,
            norms=self.norms,
            find_confirmation=self.find_confirmation if self.past is not None else None,
        )


def latest(past: Sequence[PastConfirmation], match: Callable[[PastConfirmation], bool]) -> PastConfirmation | None:
    return max((p for p in past if match(p)), key=lambda p: p.created_at, default=None)


class MemoryStore:
    """ScanStore in memory. Published results become confirmations, as in PgScanStore."""

    def __init__(self, web: FakeWeb | None = None) -> None:
        self.scans: dict[str, dict[str, Any]] = {}
        self.events: dict[tuple[str, int], TraceEvent] = {}
        self._counter = 0
        self._web = web
        self.daily: dict[date, DailyDelta] = {}
        self.daily_error: Exception | None = None
        self.confirmations: list[PastConfirmation] = []
        self.lookup_error: Exception | None = None
        self.confirmed_scans: list[str] = []  # each confirmation's scan id, in the same order
        self.model_updates: list[tuple[str, dict[str, Any]]] = []  # every update_model call, in order

    async def create(self, url: str, canonical_url: str, domain: str) -> str:
        self._counter += 1
        scan_id = f"scan{self._counter}"
        self.scans[scan_id] = {
            "id": scan_id, "url": url, "canonical_url": canonical_url, "domain": domain,
            "status": "running", "identity": None, "dims": None, "confidence": None,
            "confirmed": None, "fitbox_url": None, "model_url": None, "created_at": datetime.now(UTC),
            "model_status": None, "model_error": None, "model_source_image": None, "model_stretch": None,
            "input_tokens": 0, "output_tokens": 0, "cost_usd_estimate": 0,
        }
        return scan_id

    async def mark_awaiting(self, scan_id: str, request: Mapping[str, Any], usage: ScanUsage | None = None) -> None:
        self.scans[scan_id].update(
            status="awaiting_confirmation",
            identity=request.get("identity"),
            dims=request.get("dims"),
            confidence=request.get("confidence"),
            usage=usage,
        )

    async def mark_failed(self, scan_id: str, usage: ScanUsage | None = None) -> None:
        self.scans[scan_id].update(status="failed", usage=usage)

    async def add_daily_usage(self, day: date, delta: DailyDelta) -> float:
        if self.daily_error:
            raise self.daily_error
        row = self.daily.setdefault(day, {"scans": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
        for key, value in delta.items():
            row[key] += value  # type: ignore[literal-required]
        return row["cost_usd"]

    async def claim_for_confirmation(self, scan_id: str) -> int | None:
        scan = self.scans.get(scan_id)
        if scan is None or scan["status"] != "awaiting_confirmation":
            return None
        scan["status"] = "running"
        return max((seq for sid, seq in self.events if sid == scan_id), default=-1)

    async def get(self, scan_id: str) -> dict[str, Any] | None:
        return self.scans.get(scan_id)

    async def trace_events(self, scan_id: str) -> list[dict[str, Any]]:
        return [dict(e) for (sid, _), e in sorted(self.events.items()) if sid == scan_id]

    async def save_trace_events(self, events: Sequence[TraceEvent]) -> None:
        for event in events:
            self.events.setdefault((event["scan_id"], event["seq"]), event)

    async def fail_stale_scans(self, idle_s: float, summary: str) -> list[str]:
        now = datetime.now(UTC)
        failed = []
        for scan_id, scan in self.scans.items():
            seqs = [seq for sid, seq in self.events if sid == scan_id]
            last_activity = max([scan["created_at"], *(self.events[(scan_id, s)]["ts"] for s in seqs)])
            if scan["status"] == "running" and (now - last_activity).total_seconds() > idle_s:
                scan["status"] = "failed"
                seq = max(seqs, default=-1) + 1
                self.events[(scan_id, seq)] = {
                    "scan_id": scan_id, "seq": seq, "ts": now, "node": "backend", "kind": "error", "summary": summary,
                }
                failed.append(scan_id)
        return failed

    async def confirmation_by_url(self, canonical_url: str) -> PastConfirmation | None:
        if self.lookup_error:
            raise self.lookup_error
        return latest(self.confirmations, lambda p: p.canonical_url == canonical_url)

    async def confirmation_by_identifier(self, identifiers: Sequence[str]) -> PastConfirmation | None:
        return latest(self.confirmations, lambda p: (p.identifier or "").upper() in identifiers)

    async def save_published(self, result: PublishedScan) -> None:
        if self._web is not None:
            await self._web.save_result(result)
        dims = complete_dims(result["confirmed"])
        assert dims is not None
        self.confirmed_scans.append(result["scan_id"])
        self.confirmations.append(PastConfirmation(
            id=len(self.confirmations) + 1, created_at=datetime.now(UTC), canonical_url=result["canonical_url"],
            identifier=result["identifier"], title=result["title"], category_id=result.get("category_id"),
            dims=dims, source_method=result["source_method"], source_url=result["source_url"],
        ))
        self.scans[result["scan_id"]].update(
            status="done", confirmed=dict(result["confirmed"]), fitbox_url=result["fitbox_url"]
        )

    # --- the auto 3D model ------------------------------------------------------------------

    async def update_model(self, scan_id: str, fields: Mapping[str, Any]) -> None:
        self.model_updates.append((scan_id, dict(fields)))
        self.scans[scan_id].update(fields)

    async def ready_models_for(
        self, scan_id: str, canonical_url: str, identifiers: Sequence[str]
    ) -> list[dict[str, Any]]:
        found = []
        for past, other in reversed(list(zip(self.confirmations, self.confirmed_scans, strict=True))):
            scan = self.scans.get(other) or {}
            same = past.canonical_url == canonical_url or (past.identifier or "").upper() in identifiers
            if other != scan_id and same and scan.get("model_status") == "ready":
                found.append({"scan_id": other, "model_source_image": scan.get("model_source_image")})
        return found

    async def add_scan_usage(self, scan_id: str, usage: Any) -> None:
        scan = self.scans[scan_id]
        scan["input_tokens"] += usage.input_tokens
        scan["output_tokens"] += usage.output_tokens
        scan["cost_usd_estimate"] += usage.cost_usd

    async def last_trace_seq(self, scan_id: str) -> int:
        return max((seq for sid, seq in self.events if sid == scan_id), default=-1)

    async def fail_stale_models(self, reason: str, summary: str) -> list[str]:
        failed = []
        for scan_id, scan in self.scans.items():
            if scan.get("model_status") in ("queued", "generating"):
                scan.update(model_status="failed", model_error=reason)
                seq = await self.last_trace_seq(scan_id) + 1
                self.events[(scan_id, seq)] = {
                    "scan_id": scan_id, "seq": seq, "ts": datetime.now(UTC),
                    "node": "model3d", "kind": "error", "summary": summary,
                }
                failed.append(scan_id)
        return failed
