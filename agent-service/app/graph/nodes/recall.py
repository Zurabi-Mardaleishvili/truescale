"""recall: reuse a confirmed result for the same product identifier (plan section 4).

Runs right after parse_structured, the first point where the page's identity
(GTIN, MPN, model number) is known, and only when ScanService allows it
(`use_past`; a rescan turns it off). On a match the scan goes straight to
human_confirm with the confirmed size; the page's own candidates stay as
unchosen evidence, and a page size that disagrees is a warning (−0.30).
Lookups by canonical URL happen earlier, in POST /scans (app/api/runs.py).
A failed lookup never fails the scan: it goes on the usual way.
"""

import logging
from typing import Any

from langgraph.runtime import Runtime

from app.graph.context import ScanContext
from app.graph.state import ScanState
from app.observability.trace import emit, traced
from app.rag.confirmations import differs_warning, found_summary, lookup_identifiers, recall_update

log = logging.getLogger(__name__)

NODE = "recall"


@traced(NODE, "Looking for a confirmed result for this model")
async def recall(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    writer, find = runtime.stream_writer, runtime.context.find_confirmation
    identifiers = lookup_identifiers(state.get("identity") or {})
    if find is None or not identifiers:
        return {}
    try:
        past = await find(identifiers)
    except Exception:
        log.exception("Confirmation lookup failed")
        emit(writer, NODE, "warning", "Couldn't check for confirmed results; measuring as usual")
        return {}
    if past is None:
        emit(writer, NODE, "decision", f"No confirmed result for {', '.join(identifiers)} yet")
        return {}
    emit(writer, NODE, "decision", found_summary(past, "identifier"))
    warning = differs_warning(past, state.get("dims"), state.get("missing") or [])
    if warning:
        emit(writer, NODE, "warning", warning)
    return recall_update(past, "identifier", state.get("candidates") or [], warning)
