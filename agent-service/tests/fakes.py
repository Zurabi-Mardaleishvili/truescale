"""In-memory stand-ins for the network and the database, shared by graph and API tests."""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from app.db.queries import TraceEvent
from app.graph.context import PublishedScan, ScanContext
from app.tools.jsonld import Dimension
from app.tools.safe_fetch import FetchResult

PRODUCT_URL = "https://shop.test/products/wardrobe?utm_source=x"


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


class FakeWeb:
    """Scripted fetch and upload results; records every call."""

    def __init__(
        self,
        fetches: Sequence[FetchResult | Exception] = (),
        upload_errors: Sequence[Exception] = (),
    ) -> None:
        self._fetches = list(fetches) or [page(product_page(width=60, depth=42.5, height=170))]
        self._upload_errors = list(upload_errors)
        self.fetched: list[str] = []
        self.uploads: list[tuple[str, bytes]] = []
        self.published: list[PublishedScan] = []
        self.save_error: Exception | None = None
        self.llm_dims: list[Dimension] = []  # what the Haiku stand-in returns
        self.llm_calls: list[str] = []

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

    async def extract_with_llm(self, text: str) -> list[Dimension]:
        self.llm_calls.append(text)
        return self.llm_dims

    def context(self) -> ScanContext:
        return ScanContext(
            fetch=self.fetch, upload_glb=self.upload_glb, save_result=self.save_result,
            extract_with_llm=self.extract_with_llm,
        )


class MemoryStore:
    """ScanStore in memory."""

    def __init__(self, web: FakeWeb | None = None) -> None:
        self.scans: dict[str, dict[str, Any]] = {}
        self.events: dict[tuple[str, int], TraceEvent] = {}
        self._counter = 0
        self._web = web

    async def create(self, url: str, canonical_url: str, domain: str) -> str:
        self._counter += 1
        scan_id = f"scan{self._counter}"
        self.scans[scan_id] = {
            "id": scan_id, "url": url, "canonical_url": canonical_url, "domain": domain,
            "status": "running", "identity": None, "dims": None, "confidence": None,
            "confirmed": None, "fitbox_url": None, "model_url": None, "created_at": datetime.now(UTC),
        }
        return scan_id

    async def mark_awaiting(self, scan_id: str, request: Mapping[str, Any]) -> None:
        self.scans[scan_id].update(
            status="awaiting_confirmation",
            identity=request.get("identity"),
            dims=request.get("dims"),
            confidence=request.get("confidence"),
        )

    async def mark_failed(self, scan_id: str) -> None:
        self.scans[scan_id]["status"] = "failed"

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

    async def save_published(self, result: PublishedScan) -> None:
        if self._web is not None:
            await self._web.save_result(result)
        self.scans[result["scan_id"]].update(
            status="done", confirmed=dict(result["confirmed"]), fitbox_url=result["fitbox_url"]
        )
