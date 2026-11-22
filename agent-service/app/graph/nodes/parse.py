"""parse_structured: platform API → JSON-LD → regex → Haiku (plan section 3.2).

The rules live in app/graph/ingest.py (no I/O, shared with the eval scripts);
this node adds the two steps that need I/O: the platform API request (only
when the page doesn't embed the product data) and Haiku (only when the rules
found nothing). Identity is gathered from every source. The page HTML is
dropped from the state here, so it never reaches a checkpoint.
"""

import asyncio
import json
from typing import Any

from langgraph.runtime import Runtime

from app.budget.scan import COST_STOP, ScanCaps, ScanUsage, add_calls, cap_reached, current_usage, remaining_s
from app.graph.context import ScanContext
from app.graph.dims import assemble_dims, describe_dims, describe_partial
from app.graph.ingest import PLATFORM_NAMES, PageAnalysis, Selection, add_structured, analyse_page, page_identity, run_rules
from app.graph.nodes.fetch import fetch_store_url, status_text
from app.graph.retry import RetryableStatus
from app.graph.state import ScanState
from app.observability.trace import StreamWriter, call_metrics, emit, traced
from app.safety.ssrf import BlockedURL
from app.tools.jsonld import ProductData
from app.tools.platforms import PlatformPage, PlatformProduct, platform_product
from app.tools.safe_fetch import FetchError
from app.tools.urls import canonical_url, same_page_key

NODE = "parse_structured"
MAX_IMAGES = 8
MAX_SOURCE_TEXT = 100_000  # characters of page text kept for the verifier's quote checks


def found_summary(product: ProductData) -> str:
    if not product.syntaxes:
        return "No structured product data on the page"
    name = f"“{product.name}”" if product.name else "a product"
    count = len(product.dimensions)
    values = "value" if count == 1 else "values"
    return f"Found {name} in {', '.join(product.syntaxes)}: {count} dimension {values}"


async def _read_platform_api(runtime: Runtime[ScanContext], page: PlatformPage, url: str) -> PlatformProduct | None:
    writer, name = runtime.stream_writer, PLATFORM_NAMES[page.platform]
    emit(writer, NODE, "tool_call", f"{name} store: reading its product API")
    try:
        result = await fetch_store_url(runtime, page.api_url, NODE)
    except (FetchError, BlockedURL, RetryableStatus) as exc:
        emit(writer, NODE, "warning", f"Couldn't read the {name} product API ({exc}); using the page itself")
        return None
    if not 200 <= result.status < 300:
        emit(writer, NODE, "warning", f"The {name} product API answered {status_text(result.status)}; using the page itself")
        return None
    try:
        product = platform_product(page, json.loads(result.html), url)
    except ValueError:
        product = None
    if product is None:
        emit(writer, NODE, "warning", f"The {name} product API had no product data; using the page itself")
    return product


async def platform_step(runtime: Runtime[ScanContext], analysis: PageAnalysis, url: str) -> PlatformProduct | None:
    """The platform fast path: embedded product JSON if present, else one request to the store's API."""
    page = analysis.platform
    if page is None:
        return None
    name = PLATFORM_NAMES[page.platform]
    if analysis.embedded is not None:
        product = platform_product(page, analysis.embedded, url)
        source = "the product data embedded in the page"
    else:
        product = await _read_platform_api(runtime, page, url)
        source = "its product API"
    if product is not None:
        count = len(product.dimensions)
        emit(runtime.stream_writer, NODE, "tool_result",
             f"{name} store: read {source}; {count} dimension value{'s' if count != 1 else ''}")
    return product


NOTHING_FOUND = "No dimensions in the store's data or the page text"


def llm_skip_reason(state: ScanState, caps: ScanCaps, usage: ScanUsage) -> str | None:
    """Why the AI page reader may not run for this scan, in words for the trace; None if it may."""
    if not state.get("llm_allowed", True):
        return "Skipping the AI page reader: today's AI budget is used up"
    if (cap := cap_reached(usage, caps)) is not None:
        return COST_STOP if cap == "cost" else f"Skipping the AI page reader: this scan reached its {cap} limit"
    return None


async def _llm_step(
    selection: Selection, state: ScanState, runtime: Runtime[ScanContext], text: str
) -> ScanUsage | None:
    """Haiku, only when the rules found nothing at all. Returns the scan's new usage if it called Claude."""
    if selection.values or not text:
        return None
    usage, caps = current_usage(state), runtime.context.caps
    extract = runtime.context.extract_with_llm
    if extract is None:  # no Claude in this context (tests, scripts)
        selection.notes.append(("decision", NOTHING_FOUND))
        return None
    if (skip := llm_skip_reason(state, caps, usage)) is not None:
        emit(runtime.stream_writer, NODE, "decision", skip)
        selection.notes.append(("decision", NOTHING_FOUND))
        return None
    emit(runtime.stream_writer, NODE, "tool_call", "Asking the AI page reader (Haiku) to find the size in the page text")
    extraction = await extract(text, remaining_s(usage, caps))
    for event in extraction.events:
        emit(runtime.stream_writer, NODE, event.kind, event.summary, **call_metrics(event.usage))
    add_structured(selection, extraction.dimensions)
    if not extraction.dimensions:
        selection.notes.append(("decision", NOTHING_FOUND))
    return add_calls(usage, extraction.calls) if extraction.calls else None


def _report(writer: StreamWriter, selection: Selection) -> tuple[Any, list[str]]:
    for kind, summary in selection.notes:
        emit(writer, NODE, kind, summary)
    dims, missing = assemble_dims(selection.mm())
    if not missing:
        emit(writer, NODE, "decision", f"Complete dimensions: {describe_dims(dims)}")  # type: ignore[arg-type]
    else:
        emit(writer, NODE, "decision", f"{describe_partial(dims, missing)}; asking you to fill in the rest")
    return dims, missing


def primary_image(structured: list[str], platform_images: list[str]) -> str | None:
    """The product's main photo: the first JSON-LD image (the best Product node comes first),
    else the platform's first. app/model3d/photos.py tries it first for the 3D model."""
    return next(iter(structured), None) or next(iter(platform_images), None)


@traced(NODE, "Reading the page's data")
async def parse_structured(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    writer = runtime.stream_writer
    page = dict(state.get("page") or {})
    html = page.pop("html", None)
    if not html:
        emit(writer, NODE, "decision", "No page content to read; asking you for the dimensions")
        return {"page": page, "identity": {}, "candidates": [], "dims": None, "missing": ["shape"]}

    url = page["url"]
    analysis = await asyncio.to_thread(analyse_page, html, url)  # lxml and extruct: off the event loop
    platform = await platform_step(runtime, analysis, url)
    product = analysis.product
    emit(writer, NODE, "tool_result", found_summary(product))

    selection = await asyncio.to_thread(run_rules, analysis, platform)
    usage = await _llm_step(selection, state, runtime, analysis.text)
    dims, missing = _report(writer, selection)

    platform_images = platform.images if platform else []
    images = list(dict.fromkeys([*platform_images, *product.images]))
    page.update(
        name=product.name or (platform.name if platform else None),
        images=images[:MAX_IMAGES],
        primary_image=primary_image(product.images, platform_images),
    )
    return ({"usage": usage} if usage is not None else {}) | {
        "page": page,
        "identity": page_identity(analysis, platform),
        # Evidence is public (GET /scans/{id}): cite the page without tracking parameters.
        "candidates": selection.candidates(canonical_url(url)),
        "dims": dims,
        "missing": missing,
        "size_options": selection.size_options,
        "source_texts": {same_page_key(url): analysis.text[:MAX_SOURCE_TEXT]},
    }


async def parse_without_dims(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    """Evaluation only (--force-research in eval/run_eval.py and scripts/research_scan.py):
    parse_structured, then every size it found is dropped, so research and the verifier do the work.
    The product's name, identity and page text stay. The app always uses parse_structured."""
    update = await parse_structured(state, runtime)
    emit(runtime.stream_writer, NODE, "decision", "--force-research: ignoring the page's dimensions")
    return {**update, "candidates": [], "dims": None, "missing": ["shape"], "size_options": []}
