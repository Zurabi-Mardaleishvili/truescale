"""publish: upload the GLB to Supabase Storage, then save the result and the confirmation."""

from collections.abc import Sequence
from typing import Any

from langgraph.runtime import Runtime

from app.graph.context import PublishedScan, ScanContext
from app.graph.dims import same_dims
from app.graph.retry import with_retries
from app.graph.state import Candidate, ScanState
from app.observability.trace import emit, retry_reporter, traced
from app.rag.confirmations import product_identifier
from app.rag.norms import UNKNOWN

NODE = "publish"


def chosen(candidates: Sequence[Candidate]) -> list[Candidate]:
    """The candidates behind the dims (older checkpoints don't flag them: then all of them)."""
    flagged = [c for c in candidates if c.get("chosen")]
    return flagged or [c for c in candidates if "chosen" not in c]


def source_method(candidates: Sequence[Candidate]) -> str:
    """'json-ld', or 'json-ld+regex' when the dims combine sources."""
    return "+".join(dict.fromkeys(c["method"] for c in chosen(candidates))) or candidates[0]["method"]


def published_scan(state: ScanState, fitbox_url: str) -> PublishedScan:
    """The result row: dims from the page count as that source; anything else as the user's.
    A reused confirmed result, confirmed again unchanged, keeps the source it had."""
    confirmed = state["confirmed"]
    assert confirmed is not None
    candidates = state.get("candidates") or []
    from_page = same_dims(confirmed, state.get("dims")) and bool(candidates)
    page = state.get("page") or {}
    recalled = state.get("recalled") or {}
    method, url = (source_method(candidates), page.get("url")) if from_page else ("user", None)
    if from_page and recalled:
        method, url = recalled["source_method"], recalled["source_url"]
    return {
        "scan_id": state["scan_id"],
        "canonical_url": state["canonical_url"],
        "fitbox_url": fitbox_url,
        "confirmed": confirmed,
        "identifier": product_identifier(state.get("identity") or {}) or recalled.get("identifier"),
        "title": page.get("name"),
        "category_id": category if (category := state.get("category_id")) != UNKNOWN else None,
        "source_method": method,
        "source_url": url,
    }


@traced(NODE, "Publishing the Fit Box")
async def publish(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    writer, context = runtime.stream_writer, runtime.context
    glb = state["fitbox_glb"]
    assert glb is not None, "publish runs only after build_fitbox"
    path = f"{state['scan_id']}.glb"

    emit(writer, NODE, "tool_call", "Uploading the Fit Box to storage")
    url = await with_retries(lambda: context.upload_glb(path, glb), retry_reporter(writer, NODE))
    emit(writer, NODE, "tool_result", "Uploaded the Fit Box")

    await context.save_result(published_scan(state, url))
    emit(writer, NODE, "decision", "Saved the result")
    return {"fitbox_url": url, "fitbox_glb": None}  # don't keep the GLB in the checkpoint
