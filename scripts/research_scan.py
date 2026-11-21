"""Live check: one scan of a saved fixture through the real graph, up to the confirmation pause.

Usage (PowerShell, from agent-service/):
    uv run --env-file .env python ../scripts/research_scan.py zoommer_kingsmith_desk
    uv run --env-file .env python ../scripts/research_scan.py mozaik_nonaro_table --dump ..\\eval\\runs
    uv run --env-file .env python ../scripts/research_scan.py ikea_lack_side_table --force-research

The store page comes from eval/fixtures/<name>.html.gz (the store is never
fetched by us); render_page returns that fixture's text instead of opening a
browser. Haiku and Sonnet are called for real (extraction, research agent,
verifier judge), with the scan's normal caps; web search and web fetch run on
Anthropic's side. Prints every trace event as it arrives (what the browser's
live trace shows), then the found size, the evidence, the confidence, the
research rounds and each Claude call's usage and estimated cost.

--force-research runs the full graph with the page's dimensions ignored:
parse_structured still reads the product name, identity and page text, then
drops every size it found, so research_agent and the verifier do the work.
The fixture needs a verified size in eval/fixtures/expected.yaml; the run
ends with each side's error against it, in mm and %. render_page is off (the
saved page holds the answer); the agent may still read the store's own site
with web_fetch, and such evidence is marked "(store's own site)".

Writes nothing to the database: the run is not counted in daily_usage.
--dump <dir> saves the research agent's transcripts as JSON for debugging.
Needs only ANTHROPIC_API_KEY; LANGSMITH_TRACING=true traces the calls too.
"""

import argparse
import asyncio
import gzip
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))

import yaml  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.runtime import Runtime  # noqa: E402

from app.budget.scan import ScanCaps  # noqa: E402
from app.config import parse_bool  # noqa: E402
from app.graph.build import RUN_OPTIONS, compile_graph  # noqa: E402
from app.graph.context import ScanContext  # noqa: E402
from app.graph.dims import compare_dims  # noqa: E402
from app.graph.ingest import analyse_page  # noqa: E402
from app.graph.nodes.parse import parse_structured  # noqa: E402
from app.graph.state import ScanState  # noqa: E402
from app.llm.claude import Claude, UsageTracker, make_client, usage_line  # noqa: E402
from app.llm.extract import extract_dimensions  # noqa: E402
from app.llm.research import Research, ResearchRequest, research_dimensions  # noqa: E402
from app.observability.langsmith import env_secrets, setup_tracing  # noqa: E402
from app.observability.trace import emit, trace_from_custom  # noqa: E402
from app.tools.browser import RenderResult  # noqa: E402
from app.tools.fixtures import FixtureLibrary  # noqa: E402
from app.tools.urls import canonical_url, domain_of  # noqa: E402
from app.verify.judge import Judge  # noqa: E402

FIXTURES = ROOT / "eval" / "fixtures"
EXPECTED = FIXTURES / "expected.yaml"


def fixture_meta(name: str) -> dict[str, Any]:
    path = FIXTURES / f"{name}.json"
    if not path.exists():
        names = sorted(p.name.removesuffix(".html.gz") for p in FIXTURES.glob("*.html.gz"))
        sys.exit(f"No fixture {name!r}. Saved fixtures: {', '.join(names)}")
    return json.loads(path.read_text(encoding="utf-8"))


def verified_truth(name: str) -> dict[str, Any]:
    entry = (yaml.safe_load(EXPECTED.read_text(encoding="utf-8")) or {}).get(name) or {}
    if not entry.get("verified") or not entry.get("dims_mm") or not entry.get("shape"):
        sys.exit(f"{name} has no verified size in {EXPECTED.name}; --force-research needs one")
    return entry


def fixture_render(name: str, meta: dict[str, Any]):
    """render_page backed by the saved page: its visible text, no browser, no request to the store."""
    html = gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")
    url = meta.get("final_url") or meta["url"]
    text = analyse_page(html, url).text

    async def render(_: str) -> RenderResult:
        return RenderResult(url=url, status=200, html=html, text=text, expanded=0, network_idle=True, duration_ms=0)

    return render


async def parse_without_dims(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    """--force-research: parse_structured, then drop every size it found (name, identity and page text stay)."""
    update = await parse_structured(state, runtime)
    emit(runtime.stream_writer, "parse_structured", "decision", "--force-research: ignoring the page's dimensions")
    return {**update, "candidates": [], "dims": None, "missing": ["shape"]}


# --- output ----------------------------------------------------------------------------------------


def print_event(trace: dict[str, Any], started: float) -> None:
    metrics = []
    if trace.get("input_tokens") is not None:
        metrics.append(f"in {trace['input_tokens']}, out {trace.get('output_tokens', 0)}")
    if trace.get("cost_usd_estimate") is not None:
        metrics.append(f"${trace['cost_usd_estimate']:.4f}")
    if trace.get("duration_ms") is not None:
        metrics.append(f"{trace['duration_ms']} ms")
    tail = f"  [{', '.join(metrics)}]" if metrics else ""
    print(f"{time.perf_counter() - started:6.1f}s  {trace['node']:<16} {trace['kind']:<11} {trace['summary']}{tail}", flush=True)


def evidence_line(c: dict[str, Any], store: str) -> str:
    mark = "*" if c.get("chosen") else " "
    quote = " / ".join(c["evidence"].split("\n"))[:120]
    notes = f" [{c['match']}]" if c.get("match") else ""
    notes += " (packed)" if c.get("packed") else ""
    notes += " (store's own site)" if c["method"] == "research" and domain_of(c["source_url"]) == store else ""
    notes += f"  ({c['note']})" if c.get("note") else ""
    notes += f"  REJECTED: {c['rejected']}" if c.get("rejected") else ""
    return f"  {mark} {c['method']:<9} {c['axis']:<8} {c['value_mm']:>8g} mm  “{quote}”  {c['source_url']}{notes}"


def print_errors(dims: dict[str, Any] | None, truth: dict[str, Any]) -> None:
    print(f"\nAgainst expected.yaml ({truth['shape']} {truth['dims_mm']}):")
    if dims and dims.get("shape") != truth["shape"]:
        print(f"  shape: found {dims.get('shape')}, expected {truth['shape']}")
    for row in compare_dims(dims, truth["shape"], truth["dims_mm"]):
        if row.found_mm is None:
            print(f"  {row.name:<13} expected {row.expected_mm:>8g} mm   not found")
        else:
            print(f"  {row.name:<13} expected {row.expected_mm:>8g} mm   found {row.found_mm:>8g} mm   "
                  f"error {row.error_mm:+g} mm ({row.error_pct:+g}%)")


def report(pause: dict[str, Any] | None, state: dict[str, Any], tracker: UsageTracker, seconds: float, store: str) -> None:
    print(f"\nPaused for confirmation after {seconds:.1f} s" if pause else "\nThe run ended without pausing")
    if pause:
        print(f"Dims: {pause['dims']}   missing: {pause['missing']}")
        print(f"Confidence: {pause['confidence']} ({pause.get('confidence_level') or 'none'})   "
              f"research rounds: {state.get('research_rounds', 0)}")
        print("Evidence (chosen marked *):")
        for c in pause["evidence"]:
            print(evidence_line(c, store))
    print("\nClaude calls:")
    for i, call in enumerate(tracker.calls, 1):
        print(f"  {i}. {usage_line(call)}")
    print(f"\nScan usage: {json.dumps(state.get('usage') or {})}")
    print(f"Estimated cost of this scan: ${tracker.total().cost_usd:.4f}")


# --- the run --------------------------------------------------------------------------------------


async def main(name: str, dump: Path | None, force: bool) -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    meta = fixture_meta(name)
    truth = verified_truth(name) if force else None
    tracker = UsageTracker()
    tracer = setup_tracing(parse_bool("LANGSMITH_TRACING", os.environ.get("LANGSMITH_TRACING", "false")),
                           env_secrets(os.environ))
    client = make_client(api_key(), tracer)
    claude = Claude(client, on_usage=[tracker.record])
    runs: list[Research] = []

    async def research(request: ResearchRequest, on_event: Any) -> Research:
        result = await research_dimensions(claude, request, on_event)
        runs.append(result)
        return result

    async def no_upload(path: str, data: bytes) -> str:
        raise AssertionError("the script stops at the confirmation pause")

    async def no_save(result: Any) -> None:
        raise AssertionError("the script stops at the confirmation pause")

    context = ScanContext(
        fetch=FixtureLibrary().fetch, upload_glb=no_upload, save_result=no_save, caps=ScanCaps(),
        extract_with_llm=lambda text, timeout_s: extract_dimensions(claude, text, timeout_s),
        render=None if force else fixture_render(name, meta), research=research, judge=Judge(claude),
    )
    url = meta["url"]
    start = {"scan_id": f"script-{name}", "url": url, "canonical_url": canonical_url(url), "research_rounds": 0, "llm_allowed": True}
    config = {"configurable": {"thread_id": start["scan_id"]}}
    graph = compile_graph(InMemorySaver(), parse_without_dims) if force else compile_graph(InMemorySaver())
    pause: dict[str, Any] | None = None
    started = time.perf_counter()
    print(f"Scanning {name}{' (--force-research)' if force else ''}: {url}\n")
    try:
        async for part in graph.astream(start, config, context=context, **RUN_OPTIONS):
            if part["type"] == "custom" and (trace := trace_from_custom(part["data"])):
                print_event(dict(trace), started)
            elif part["type"] == "updates" and "__interrupt__" in part["data"]:
                pause = part["data"]["__interrupt__"][0].value
        state = (await graph.aget_state(config)).values
    finally:
        await client.close()
        if tracer is not None:
            tracer.flush(5.0)
            print("Traced to LangSmith")

    report(pause, state, tracker, time.perf_counter() - started, domain_of(meta.get("final_url") or url))
    if truth is not None:
        print_errors(pause["dims"] if pause else None, truth)
    save_transcripts(dump, f"{name}{'.force' if force else ''}.research.json", runs)


def save_transcripts(dump: Path | None, filename: str, runs: list[Research]) -> None:
    if dump is None or not runs:
        return
    dump.mkdir(parents=True, exist_ok=True)
    path = dump / filename
    path.write_text(json.dumps([transcript(r) for r in runs], ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"Transcript: {path}")


def transcript(result: Research) -> dict[str, Any]:
    def plain(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(exclude_none=True)
        if isinstance(value, dict):
            return {k: plain(v) for k, v in value.items()}
        if isinstance(value, list):
            return [plain(v) for v in value]
        return value

    return {"outcome": result.outcome, "reason": result.reason, "messages": plain(result.messages),
            "report": plain(result.report)}


def api_key() -> str:
    """The key from the environment (uv's --env-file); never printed."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        sys.exit("ANTHROPIC_API_KEY is not set: run with  uv run --env-file .env python ...")
    return key


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("fixture")
    parser.add_argument("--dump", type=Path, help="directory for the research transcripts (JSON)")
    parser.add_argument("--force-research", action="store_true",
                        help="ignore the page's sizes, run the full graph, and score against expected.yaml")
    args = parser.parse_args()
    asyncio.run(main(args.fixture, args.dump, args.force_research))
