"""Conditional edges (plan section 3.6).

A complete set of dimensions from the page goes to the verifier. Anything
less (nothing, or a partial size such as a pot's diameter without its
height) goes to the research agent first; it skips itself when the AI
budget or the scan's caps don't allow it, and passes on to the verifier.

The verifier decides whether to send the scan back to research (its
feedback, at most 2 research rounds, within the caps) and records that in
retry_research; otherwise the scan goes on to human_confirm.

Confirmed results (app/rag/confirmations.py): a scan that POST /scans already
matched by canonical URL starts at human_confirm. Otherwise, when allowed
(`use_past`) and the page names a GTIN, MPN or model number, parse_structured
goes to recall first; a match goes to human_confirm, no match on as usual.
"""

from typing import Literal

from app.graph.state import ScanState
from app.rag.confirmations import lookup_identifiers


def route_start(state: ScanState) -> Literal["human_confirm", "fetch_page"]:
    return "human_confirm" if state.get("recalled") else "fetch_page"


def route_found(state: ScanState) -> Literal["verifier", "research_agent"]:
    complete = bool(state.get("dims")) and not state.get("missing")
    return "verifier" if complete else "research_agent"


def route_after_parse(state: ScanState) -> Literal["recall", "verifier", "research_agent"]:
    if state.get("use_past") and lookup_identifiers(state.get("identity") or {}):
        return "recall"
    return route_found(state)


def route_after_recall(state: ScanState) -> Literal["human_confirm", "verifier", "research_agent"]:
    return "human_confirm" if state.get("recalled") else route_found(state)


def route_after_verify(state: ScanState) -> Literal["research_agent", "human_confirm"]:
    return "research_agent" if state.get("retry_research") else "human_confirm"
