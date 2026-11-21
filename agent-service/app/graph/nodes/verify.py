"""verifier: a placeholder that passes when dimensions exist, with a computed starting confidence.

The confidence uses plan section 3.5's base per source (the weakest source in
the dims wins) and its −0.30 for a possible packed size. The full rules,
norms check and LLM judge (plan section 3.4) replace the rest in Stage 2.
"""

from collections.abc import Sequence
from typing import Any

from langgraph.runtime import Runtime

from app.graph.context import ScanContext
from app.graph.state import Candidate, ScanState
from app.observability.trace import emit, traced

NODE = "verifier"
BASE_CONFIDENCE: dict[str, float] = {
    "shopify": 0.90, "woocommerce": 0.90, "json-ld": 0.90, "microdata": 0.90, "opengraph": 0.90,
    "regex": 0.80,
    "llm": 0.70,
    "research": 0.60,  # plan 3.5's "other retailer"; source kind and identifier checks come with the full verifier
}
UNKNOWN_SOURCE_CONFIDENCE = 0.70
PACKED_PENALTY = 0.30
SOURCE_TEXT = {"regex": "the page text", "llm": "AI extraction from the page text", "research": "web research"}


def chosen(candidates: Sequence[Candidate]) -> list[Candidate]:
    """The candidates behind the dims (older checkpoints don't flag them: then all of them)."""
    flagged = [c for c in candidates if c.get("chosen")]
    return flagged or [c for c in candidates if "chosen" not in c]


def confidence(candidates: Sequence[Candidate]) -> float:
    used = chosen(candidates)
    base = min((BASE_CONFIDENCE.get(c["method"], UNKNOWN_SOURCE_CONFIDENCE) for c in used), default=UNKNOWN_SOURCE_CONFIDENCE)
    penalty = PACKED_PENALTY if any(c.get("packed") for c in used) else 0.0
    return round(base - penalty, 2)


def sources_text(candidates: Sequence[Candidate]) -> str:
    methods = dict.fromkeys(c["method"] for c in chosen(candidates))
    names = dict.fromkeys(SOURCE_TEXT.get(m, "the store's structured data") for m in methods)
    return " and ".join(names) or "the page"


@traced(NODE, "Checking the dimensions")
async def verifier(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    writer = runtime.stream_writer
    if not state.get("dims"):
        emit(writer, NODE, "decision", "No dimensions to check")
        return {"verifier_feedback": "No dimensions found.", "confidence": None}
    if missing := state.get("missing"):
        gaps = ", ".join(m.removesuffix("_mm") for m in missing)
        emit(writer, NODE, "decision", f"Dimensions incomplete (missing {gaps}); you'll fill in the rest")
        return {"verifier_feedback": f"Missing {gaps}.", "confidence": None}
    candidates = state.get("candidates") or []
    if any(c.get("packed") for c in chosen(candidates)):
        emit(writer, NODE, "warning", "These may be the packed (shipping) size, not the product itself")
    emit(writer, NODE, "decision", f"Basic check passed: dimensions come from {sources_text(candidates)}")
    return {"verifier_feedback": None, "confidence": confidence(candidates)}
