"""Conditional edges (plan section 3.6).

Until the research agent exists (Stage 2), a scan without a complete set of
dimensions goes straight to human_confirm with what it found and the list of
missing fields, and the user types in the rest.
"""

from typing import Literal

from app.graph.state import ScanState


def route_after_parse(state: ScanState) -> Literal["verifier", "human_confirm"]:
    complete = bool(state.get("dims")) and not state.get("missing")
    return "verifier" if complete else "human_confirm"
