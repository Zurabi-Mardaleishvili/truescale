"""publish: upload the GLB to Supabase Storage, then save the result and the confirmation."""

from typing import Any

from langgraph.runtime import Runtime

from app.graph.context import PublishedScan, ScanContext
from app.graph.dims import same_dims
from app.graph.retry import with_retries
from app.graph.state import ScanState
from app.observability.trace import emit, retry_reporter, traced

NODE = "publish"
IDENTIFIER_KEYS = ("gtin", "mpn", "model", "sku")  # most specific first


def published_scan(state: ScanState, fitbox_url: str) -> PublishedScan:
    """The result row: dims from the page count as that source; anything else as the user's."""
    confirmed = state["confirmed"]
    assert confirmed is not None
    candidates = state.get("candidates") or []
    from_page = same_dims(confirmed, state.get("dims")) and bool(candidates)
    identity = state.get("identity") or {}
    page = state.get("page") or {}
    return {
        "scan_id": state["scan_id"],
        "canonical_url": state["canonical_url"],
        "fitbox_url": fitbox_url,
        "confirmed": confirmed,
        "identifier": next((identity[k] for k in IDENTIFIER_KEYS if identity.get(k)), None),
        "title": page.get("name"),
        "source_method": candidates[0]["method"] if from_page else "user",
        "source_url": page.get("url") if from_page else None,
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
