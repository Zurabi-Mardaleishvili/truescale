"""What the graph's nodes need from outside, passed per run as LangGraph context.

Nodes reach the network and the database only through ScanContext, so tests
run the real graph with fakes. `live_context` wires the real implementations.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import NotRequired, Protocol, TypedDict

import httpx

from app.budget.scan import ScanCaps
from app.config import Settings
from app.graph.state import Dims
from app.llm.claude import Claude
from app.llm.extract import Extraction, LlmEvent, extract_dimensions
from app.llm.diagram import read_dimension_diagram
from app.llm.research import Research, ResearchRequest, research_dimensions
from app.rag.confirmations import PastConfirmation
from app.rag.norms import Classification, NormsCatalog, NormsClassifier
from app.verify.judge import Judge, PackedQuestion, VariantQuestion, Verdict
from app.verify.rules import CategoryNorm
from app.storage.supabase import upload_bytes
from app.tools.browser import RenderResult, render_page
from app.tools.diagram_tool import DiagramReader
from app.tools.fixtures import FixtureLibrary
from app.tools.safe_fetch import FetchResult, safe_fetch

log = logging.getLogger(__name__)

FITBOX_BUCKET = "fitboxes"


class JudgeLike(Protocol):
    async def packed(self, question: PackedQuestion, timeout_s: float) -> Verdict: ...
    async def same_variant(self, question: VariantQuestion, timeout_s: float) -> Verdict: ...


class NormsLike(Protocol):
    """Category norms (app/rag/norms.py): the catalog and the one-call Haiku classifier."""

    def get(self, category_id: str | None) -> CategoryNorm | None: ...
    async def classify(self, title: str, timeout_s: float) -> Classification: ...


class PublishedScan(TypedDict):
    scan_id: str
    canonical_url: str
    fitbox_url: str
    confirmed: Dims
    identifier: str | None  # gtin, mpn, model or sku
    title: str | None
    category_id: NotRequired[str | None]  # category_norms id; None when unknown
    source_method: str  # json-ld | microdata | user
    source_url: str | None


@dataclass(frozen=True)
class ScanContext:
    fetch: Callable[[str], Awaitable[FetchResult]]
    upload_glb: Callable[[str, bytes], Awaitable[str]]  # (path in bucket, bytes) -> public URL
    save_result: Callable[[PublishedScan], Awaitable[None]]
    # Haiku reads the page text when the rules find nothing: (text, time limit in s) → Extraction.
    # None: no Claude (tests, scripts), the step is skipped.
    extract_with_llm: Callable[[str, float], Awaitable[Extraction]] | None = None
    caps: ScanCaps = ScanCaps()  # per-scan limits on Claude use (plan 3.8)
    # Headless Chromium (app/tools/browser.py); None when ENABLE_BROWSER is off or in DEV_FIXTURES mode.
    render: Callable[[str], Awaitable[RenderResult]] | None = None
    # Sonnet's web research (app/llm/research.py): (request, trace-event hook) → Research.
    # None: no Claude (tests, scripts), the step is skipped.
    research: Callable[[ResearchRequest, Callable[[LlmEvent], None]], Awaitable[Research]] | None = None
    # read_dimension_diagram (app/llm/diagram.py): Sonnet vision on a product drawing, a tool of the
    # research agent. None (ENABLE_DIAGRAM_READER off, or no Claude): the agent doesn't get the tool.
    read_diagram: DiagramReader | None = None
    # The verifier's LLM judge (app/verify/judge.py). None: undecided questions stay undecided.
    judge: JudgeLike | None = None
    # Category norms (plan 4): the verifier classifies the product title once per scan and checks
    # the size against its category. None (no Claude, or an empty catalog): plausibility isn't checked.
    norms: NormsLike | None = None
    # Past confirmations by product identifier (app/rag/confirmations.py), checked right after
    # parse_structured. None: not checked. (The canonical-URL lookup happens in POST /scans.)
    find_confirmation: Callable[[Sequence[str]], Awaitable[PastConfirmation | None]] | None = None


def live_context(
    http: httpx.AsyncClient,
    settings: Settings,
    save_result: Callable[[PublishedScan], Awaitable[None]],
    claude: Claude | None = None,
    norms: NormsCatalog | None = None,
    find_confirmation: Callable[[Sequence[str]], Awaitable[PastConfirmation | None]] | None = None,
) -> ScanContext:
    async def upload_glb(path: str, data: bytes) -> str:
        return await upload_bytes(
            http, settings.supabase_url, settings.supabase_secret_key, FITBOX_BUCKET, path, data
        )

    fetch: Callable[[str], Awaitable[FetchResult]] = safe_fetch
    if settings.dev_fixtures:
        library = FixtureLibrary()
        log.warning("DEV_FIXTURES is on: store pages come from eval/fixtures (%s)", ", ".join(library.names()))
        fetch = library.fetch
    render = render_page if settings.enable_browser and not settings.dev_fixtures else None
    extract = partial(extract_dimensions, claude) if claude is not None else None
    research = partial(research_dimensions, claude) if claude is not None else None
    read_diagram: DiagramReader | None = None
    if claude is not None and settings.enable_diagram_reader:
        read_diagram = partial(read_dimension_diagram, claude)  # (image URL, product, time limit)
    return ScanContext(
        fetch=fetch, upload_glb=upload_glb, save_result=save_result, render=render,
        extract_with_llm=extract, research=research, caps=ScanCaps(max_cost_usd=settings.max_scan_usd),
        read_diagram=read_diagram,
        judge=Judge(claude) if claude is not None else None,
        norms=NormsClassifier(claude, norms) if claude is not None and norms else None,
        find_confirmation=find_confirmation,
    )
