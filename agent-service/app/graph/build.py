"""The scan graph for the thin slice (plan sections 3.1 and 3.6).

    START ─ confirmed result for this URL (found by POST /scans) ─────────────────────► human_confirm
      └► fetch_page → parse_structured ─ identifier ─► recall ─ confirmed result ─────► human_confirm
                                       │                └ none ┐
                                       ├ complete dims ────────┴► verifier ─ pass ─► human_confirm → build_fitbox → publish
                                       └ none or partial ─► research_agent ─┘   │
                                                                ▲ feedback (≤ 2 rounds)
                                                                └───────────────┘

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
from app.graph.nodes.recall import recall
from app.graph.nodes.research import research_agent
from app.graph.nodes.verify import verifier
from app.graph.routing import route_after_parse, route_after_recall, route_after_verify, route_start
from app.graph.state import ScanState

ScanGraph = CompiledStateGraph[ScanState, ScanContext, ScanState, ScanState]

# Passed to every astream call. "updates" carries the interrupt, "custom" the trace events.
RUN_OPTIONS: dict[str, Any] = {
    "stream_mode": ["updates", "custom"],
    "version": "v2",
    "durability": "exit",
}


def build_graph(parse_node: Any = parse_structured) -> StateGraph[ScanState, ScanContext, ScanState, ScanState]:
    """The scan graph. `parse_node` replaces parse_structured for evaluation runs
    (scripts/research_scan.py --force-research); the app always uses the default."""
    builder = StateGraph(ScanState, context_schema=ScanContext)
    builder.add_node("fetch_page", fetch_page)  # retries inside, so it can fall back to manual entry
    builder.add_node("parse_structured", parse_node)
    builder.add_node("recall", recall)  # a confirmed result for the same identifier
    builder.add_node("research_agent", research_agent)  # no node retries: a rerun would pay for the searches again
    builder.add_node("verifier", verifier)
    builder.add_node("human_confirm", human_confirm)
    builder.add_node("build_fitbox", build_fitbox)
    builder.add_node("publish", publish)  # upload retries inside, reported as trace events

    builder.add_conditional_edges(START, route_start)
    builder.add_edge("fetch_page", "parse_structured")
    builder.add_conditional_edges("parse_structured", route_after_parse)
    builder.add_conditional_edges("recall", route_after_recall)
    builder.add_edge("research_agent", "verifier")
    builder.add_conditional_edges("verifier", route_after_verify)
    builder.add_edge("human_confirm", "build_fitbox")
    builder.add_edge("build_fitbox", "publish")
    builder.add_edge("publish", END)
    return builder


def compile_graph(checkpointer: BaseCheckpointSaver[Any], parse_node: Any = parse_structured) -> ScanGraph:
    return build_graph(parse_node).compile(checkpointer=checkpointer)


async def create_checkpointer(pool: Pool) -> AsyncPostgresSaver:
    """The checkpointer on the shared pool; setup() creates or migrates its tables (safe on every start)."""
    checkpointer = AsyncPostgresSaver(pool)  # type: ignore[arg-type]  # pool rows are dict_row, as it needs
    await checkpointer.setup()
    return checkpointer
