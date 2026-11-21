"""human_confirm: pause for the user (plan section 3.6).

On resume LangGraph runs this node again from the top, so nothing may happen
before `interrupt()`: no events, no writes. The API reports the pause itself
when it sees the interrupt in the stream.
"""

from typing import Any

from langgraph.runtime import Runtime
from langgraph.types import interrupt

from app.graph.context import ScanContext
from app.graph.dims import describe_dims, same_dims
from app.graph.state import Dims, ScanState
from app.observability.trace import emit
from app.rag.confirmations import public_recall

NODE = "human_confirm"


def confirmation_request(state: ScanState) -> dict[str, Any]:
    """What the confirm form shows: the interrupt payload."""
    page = state.get("page") or {}
    return {
        "dims": state.get("dims"),
        "missing": state.get("missing") or [],
        "confidence": state.get("confidence"),
        "confidence_level": state.get("confidence_level"),
        "evidence": state.get("candidates") or [],
        "size_options": state.get("size_options") or [],
        "images": page.get("images") or [],
        "identity": state.get("identity") or {},
        "name": page.get("name"),
        "recalled": public_recall(state.get("recalled")),  # a confirmed result: when, and how it matched
    }


async def human_confirm(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    decision: Dims = interrupt(confirmation_request(state))
    verb = "confirmed" if same_dims(decision, state.get("dims")) else "entered"
    emit(runtime.stream_writer, NODE, "decision", f"You {verb} {describe_dims(decision)}")
    return {"confirmed": decision}
