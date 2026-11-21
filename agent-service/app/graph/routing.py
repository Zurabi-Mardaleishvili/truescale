"""Conditional edges (plan section 3.6).

A complete set of dimensions from the page goes to the verifier. Anything
less (nothing, or a partial size such as a pot's diameter without its
height) goes to the research agent first; it skips itself when the AI
budget or the scan's caps don't allow it, and passes on to the verifier.
The verifier → research_agent feedback loop comes with the full verifier
(plan 3.4); until then the verifier always goes on to human_confirm.
"""

from typing import Literal

from app.graph.state import ScanState


def route_after_parse(state: ScanState) -> Literal["verifier", "research_agent"]:
    complete = bool(state.get("dims")) and not state.get("missing")
    return "verifier" if complete else "research_agent"
