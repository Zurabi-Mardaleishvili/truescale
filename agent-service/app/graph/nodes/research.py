"""research_agent: Sonnet looks for the size on the web when the page didn't give a complete Fit Box (plan 3.1).

Skipped (with a trace event) when today's AI budget is used up, when the
scan already reached a cap, or when no Claude is configured; the scan then
goes on with what the page gave, and the user enters the rest.

The agent's candidates become evidence-panel candidates (method "research";
"diagram" for sizes read from a dimension drawing, with the image as the
source and the page it is on as page_url).
Values the page already gave stay; research fills only the missing axes,
from the best candidate: a product size before a packed size, an exact
product match before a likely one, then the manufacturer's documents before
other sources. Candidates whose match is "uncertain" never fill an axis:
they are listed as evidence with a warning, for the user to check on the
confirm form.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from langgraph.runtime import Runtime

from app.budget.scan import current_usage
from app.graph.context import ScanContext
from app.graph.dims import assemble_dims, describe_dims, describe_partial, used_axes
from app.graph.nodes.parse import llm_skip_reason
from app.graph.state import Candidate, Dims, ScanState
from app.llm.extract import LlmEvent
from app.llm.research import METHOD_TEXT, Research, ResearchCandidate, ResearchRequest, merge_logs
from app.observability.trace import call_metrics, emit, traced
from app.tools.door_depth import with_door
from app.tools.urls import domain_of, same_page_key

NODE = "research_agent"
RESEARCH_METHODS = ("research", "diagram")
METHOD_RANK = ("manufacturer_document", "manufacturer_page", "store_page", "diagram", "retailer_page", "other")
MATCH_RANK = ("exact", "likely", "uncertain")


def best_first(candidates: Sequence[ResearchCandidate]) -> list[ResearchCandidate]:
    """Product sizes before packed sizes, then exact matches, then by source kind; the agent's order otherwise."""
    return sorted(candidates, key=lambda c: (c.packed, MATCH_RANK.index(c.match), METHOD_RANK.index(c.method)))


def to_candidates(found: ResearchCandidate, page_url: str | None = None) -> list[Candidate]:
    """`page_url`: for a diagram, the page the image is on."""
    diagram = found.method == "diagram"
    out: list[Candidate] = []
    for d in found.dims:
        candidate: Candidate = {
            "axis": d.axis,
            "value_mm": d.value_mm,
            "method": "diagram" if diagram else "research",
            "field": METHOD_TEXT[found.method],
            "evidence": found.evidence,
            "source_url": found.source_url,
            "unit": found.unit,
            "match": found.match,
            "source_kind": found.method,
            "chosen": False,
        }
        if diagram and page_url:
            candidate["page_url"] = page_url
        if found.packed:
            candidate["packed"] = True
        if note := found.note.strip():
            # A door note belongs to the depth; anything else (an extended size) to every side.
            if d.axis == "depth" or not with_door("depth", "", note):
                candidate["note"] = note
        out.append(candidate)
    return out


def merge(
    page: Sequence[Candidate], found: Sequence[ResearchCandidate], diagram_pages: Mapping[str, str] | None = None,
) -> tuple[list[Candidate], Dims | None, list[str]]:
    """The page's chosen values plus research values for the axes still missing.

    Returns every candidate (page first, then research, best source first), the
    dims and the fields still missing. Research candidates that fill an axis are
    marked chosen. Uncertain matches are kept as evidence but never chosen.
    """
    values = {c["axis"]: c["value_mm"] for c in page if c.get("chosen")}
    seen = {_same(c) for c in page}
    researched: list[Candidate] = []
    pages = {same_page_key(image): page for image, page in (diagram_pages or {}).items()}
    for item in best_first(found):
        for candidate in to_candidates(item, pages.get(same_page_key(item.source_url))):
            if _same(candidate) in seen:  # a later round found the same value in the same place again
                continue
            seen.add(_same(candidate))
            if item.match == "uncertain":
                if not item.packed:
                    candidate["to_check"] = True  # never chosen: the user may check and use it
            elif candidate["axis"] not in values:
                values[candidate["axis"]] = candidate["value_mm"]
                candidate["chosen"] = True
            researched.append(candidate)
    dims, missing = assemble_dims(values)
    used = used_axes(values)
    for candidate in researched:  # a filled axis the Fit Box doesn't use (a box side next to a diameter)
        if candidate["chosen"] and candidate["axis"] not in used:
            candidate["chosen"] = False
    return [*page, *researched], dims, missing


def _same(c: Candidate) -> tuple[str, str, float, str]:
    return (same_page_key(c["source_url"]), c["axis"], round(c["value_mm"], 1), c["evidence"])


def found_text(state: ScanState) -> str | None:
    dims, missing = state.get("dims"), state.get("missing") or []
    if not dims:
        return None
    return describe_partial(dims, missing) if missing else describe_dims(dims)


def outcome_summary(result: Research, dims: Dims | None, missing: list[str], added: bool = True) -> str:
    if result.outcome != "found":
        return "No size from the web; asking you to enter the dimensions"
    if not added and all(c.match == "uncertain" for c in result.candidates):
        return "Only uncertain matches on the web; asking you to check them and enter the dimensions"
    if not added:
        return "Nothing new from the web (only values the page already gave); asking you to fill in the rest"
    sources = ", ".join(dict.fromkeys(METHOD_TEXT[c.method] for c in result.candidates))
    if dims and not missing:
        return f"Research found {describe_dims(dims)} (from {sources})"
    return f"Research found part of the size (from {sources}): {describe_partial(dims, missing)}; asking you to fill in the rest"


def uncertain_warning(item: ResearchCandidate) -> str:
    sizes = ", ".join(f"{d.axis} {d.value_mm:g} mm" for d in item.dims)
    return (f"Possible match only ({sizes}, {METHOD_TEXT[item.method]} on {domain_of(item.source_url)}): "
            "not used; shown on the confirm form for you to check")


@traced(NODE, "Looking for the size on the web")
async def research_agent(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    writer, context = runtime.stream_writer, runtime.context
    rounds = state.get("research_rounds", 0) + 1
    usage, caps = current_usage(state), context.caps
    if context.research is None:
        emit(writer, NODE, "decision", "Web research is switched off; asking you for the missing dimensions")
        return {"research_rounds": rounds}
    if (skip := llm_skip_reason(state, caps, usage)) is not None:
        emit(writer, NODE, "decision", skip.replace("the AI page reader", "web research"))
        return {"research_rounds": rounds}

    page = state.get("page") or {}
    request = ResearchRequest(
        url=state["url"], final_url=page.get("url"), name=page.get("name"),
        identity=state.get("identity") or {}, found=found_text(state),
        feedback=state.get("verifier_feedback"),
        round=rounds, usage=usage, caps=caps, render=context.render, earlier=state.get("research_log"),
        images=tuple(page.get("images") or ()), read_diagram=context.read_diagram,
    )

    def on_event(event: LlmEvent) -> None:
        emit(writer, NODE, event.kind, event.summary, **call_metrics(event.usage))

    result = await context.research(request, on_event)
    update: dict[str, Any] = {"research_rounds": rounds, "usage": result.usage,
                              "research_log": merge_logs(state.get("research_log"), result.log)}
    if result.outcome == "found":
        candidates, dims, missing = merge(state.get("candidates") or [], result.candidates, result.diagram_pages)
        texts = {**(state.get("source_texts") or {}), **{same_page_key(u): t for u, t in result.texts.items()}}
        update |= {"candidates": candidates, "dims": dims, "missing": missing, "source_texts": texts}
        added = any(c["method"] in RESEARCH_METHODS and c.get("chosen") for c in candidates)
    else:
        dims, missing, added = state.get("dims"), state.get("missing") or ["shape"], False
    if result.report is not None and result.report.summary:  # the agent's own one-line summary
        emit(writer, NODE, "decision", f"Research agent: {result.reason}")
    for item in result.candidates:
        if item.match == "uncertain":
            emit(writer, NODE, "warning", uncertain_warning(item))
    emit(writer, NODE, "decision", outcome_summary(result, dims, missing, added))
    return update
