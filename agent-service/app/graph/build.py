"""The scan graph for the thin slice (plan sections 3.1 and 3.6).

    fetch_page → parse_structured ─ complete dims ──────────► verifier ─► human_confirm → build_fitbox → publish
                                   └ none or partial ─► research_agent ─┘

Runs use durability="exit" (see RUN_OPTIONS): the checkpoint is written once
when the graph pauses at human_confirm and once when it ends, instead of
after every node. That keeps round trips to the database in Singapore few.
"""

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.db.pool import Pool
from app.graph.context import ScanContext
from app.graph.nodes.confirm import human_confirm
from app.graph.nodes.fetch import fetch_page
from app.graph.nodes.fitbox import build_fitbox
from app.graph.nodes.parse import parse_structured
from app.graph.nodes.publish import publish
from app.graph.nodes.research import research_agent
from app.graph.nodes.verify import verifier
from app.graph.routing import route_after_parse
from app.graph.state import ScanState

ScanGraph = CompiledStateGraph[ScanState, ScanContext, ScanState, ScanState]

# Passed to every astream call. "updates" carries the interrupt, "custom" the trace events.
RUN_OPTIONS: dict[str, Any] = {
    "stream_mode": ["updates", "custom"],
    "version": "v2",
    "durability": "exit",
}


def build_graph() -> StateGraph[ScanState, ScanContext, ScanState, ScanState]:
    builder = StateGraph(ScanState, context_schema=ScanContext)
    builder.add_node("fetch_page", fetch_page)  # retries inside, so it can fall back to manual entry
    builder.add_node("parse_structured", parse_structured)
    builder.add_node("research_agent", research_agent)  # no node retries: a rerun would pay for the searches again
    builder.add_node("verifier", verifier)
    builder.add_node("human_confirm", human_confirm)
    builder.add_node("build_fitbox", build_fitbox)
    builder.add_node("publish", publish)  # upload retries inside, reported as trace events

    builder.add_edge(START, "fetch_page")
    builder.add_edge("fetch_page", "parse_structured")
    builder.add_conditional_edges("parse_structured", route_after_parse)
    builder.add_edge("research_agent", "verifier")
    builder.add_edge("verifier", "human_confirm")  # Stage 2: route_after_verify → research_agent
    builder.add_edge("human_confirm", "build_fitbox")
    builder.add_edge("build_fitbox", "publish")
    builder.add_edge("publish", END)
    return builder


def compile_graph(checkpointer: BaseCheckpointSaver[Any]) -> ScanGraph:
    return build_graph().compile(checkpointer=checkpointer)


async def create_checkpointer(pool: Pool) -> AsyncPostgresSaver:
    """The checkpointer on the shared pool; setup() creates or migrates its tables (safe on every start)."""
    checkpointer = AsyncPostgresSaver(pool)  # type: ignore[arg-type]  # pool rows are dict_row, as it needs
    await checkpointer.setup()
    return checkpointer
