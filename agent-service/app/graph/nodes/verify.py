"""verifier: a placeholder that passes when dimensions exist.

The rules, norms check and LLM judge (plan section 3.4) replace it in Stage 2.
"""

from typing import Any

from langgraph.runtime import Runtime

from app.graph.context import ScanContext
from app.graph.state import ScanState
from app.observability.trace import emit, traced

NODE = "verifier"
STRUCTURED_DATA_CONFIDENCE = 0.90  # plan 3.5: base for platform data or JSON-LD


@traced(NODE, "Checking the dimensions")
async def verifier(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    writer = runtime.stream_writer
    if not state.get("dims"):
        emit(writer, NODE, "decision", "No dimensions to check")
        return {"verifier_feedback": "No dimensions found.", "confidence": None}
    emit(writer, NODE, "decision", "Basic check passed: dimensions come from the store's structured data")
    return {"verifier_feedback": None, "confidence": STRUCTURED_DATA_CONFIDENCE}
