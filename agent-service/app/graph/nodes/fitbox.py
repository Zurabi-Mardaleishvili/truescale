"""build_fitbox: the confirmed dimensions as a GLB (millimetres in, metres out)."""

import asyncio
from typing import Any

from langgraph.runtime import Runtime

from app.geometry.fitbox import build_fitbox_glb
from app.graph.context import ScanContext
from app.graph.dims import describe_dims
from app.graph.state import ScanState
from app.observability.trace import emit, traced

NODE = "build_fitbox"


@traced(NODE, "Building the Fit Box")
async def build_fitbox(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    confirmed = state["confirmed"]
    assert confirmed is not None, "build_fitbox runs only after human_confirm"
    glb = await asyncio.to_thread(build_fitbox_glb, confirmed)
    size_kb = max(1, len(glb) // 1024)
    emit(runtime.stream_writer, NODE, "tool_result", f"Built {describe_dims(confirmed)} ({size_kb} KB)")
    return {"fitbox_glb": glb}
