"""Evaluation runner (plan sections 8 and 9): every URL in eval/urls.txt through the graph, up to the confirm form.

Usage (PowerShell, from agent-service/):
    uv run --env-file .env python ../eval/run_eval.py
    uv run --env-file .env python ../eval/run_eval.py --max-usd 0.50 --only alta_samsung_fridge ikea_lack_side_table
    uv run --env-file .env python ../eval/run_eval.py --force-research --max-usd 1.50

Each scan runs the real graph (fetch_page → parse_structured → research_agent ⇄
verifier) with real Haiku and Sonnet calls and the normal per-scan caps, on an
in-memory checkpointer, and stops at the human_confirm interrupt: nothing is
published or written to the database, so these scans don't count in
daily_usage. A URL with a saved fixture is served only from eval/fixtures (no
live request to the store, its product API included), and render_page returns
the fixture's text; a URL without one is fetched live through safe_fetch, with
the browser off. Runs aren't traced to LangSmith, so times are the pipeline's.

Writes eval/results/<date>.md (and the same data as .json) with, per URL:
expected vs found dims, the error per side in mm and %, the path taken
(platform data, JSON-LD, regex, Haiku, research agent, judge), research
rounds, confidence, cost and time; then the totals: share within 2% and 5% of
the verified size, average cost per scan, total cost, share of scans with no
AI call. Two scans run at a time; no new scan starts once the run's estimated
cost passes --max-usd (default 1.00).

--force-research measures the research agent: every fixture with a verified
size runs the full graph with the page's sizes ignored (parse_structured
keeps the name, identity and page text, then drops every size), so
research_agent and the verifier find the size. render_page is off (the saved
page holds the answer); the agent may still read the store's own site with
web_fetch, and the report counts those answers. Written to
eval/results/<date>-research.md.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))
# Evaluation runs aren't traced to LangSmith: LangGraph would trace every run on its own
# when .env says LANGSMITH_TRACING=true, and the uploads add seconds that aren't the pipeline's.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import yaml  # noqa: E402

from app.graph.dims import DimError, compare_dims, describe_dims  # noqa: E402

EVAL = ROOT / "eval"
FIXTURES = EVAL / "fixtures"
RESULTS = EVAL / "results"
CONCURRENCY = 2
WITHIN = (2.0, 5.0)  # percent

PAGE_METHODS = {
    "shopify": "platform", "woocommerce": "platform",
    "json-ld": "JSON-LD", "microdata": "microdata", "opengraph": "Open Graph",
    "regex": "regex", "llm": "Haiku",
}


# --- inputs ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EvalUrl:
    name: str
    url: str


def read_urls(text: str) -> list[EvalUrl]:
    """'<name> <url>' per line; blank lines and # comments skipped."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, url = line.partition(" ")
        if url.strip():
            out.append(EvalUrl(name, url.strip()))
    return out


def verified(expected: Mapping[str, Any], name: str) -> dict[str, Any] | None:
    """The hand-verified size for a fixture, or None when it isn't verified yet."""
    entry = expected.get(name) or {}
    if entry.get("verified") and entry.get("dims_mm") and entry.get("shape"):
        return entry
    return None


# --- one scan's result ---------------------------------------------------------------------------------


@dataclass
class ScanResult:
    name: str
    url: str
    status: str = "ok"  # ok | error | skipped
    error: str | None = None
    expected_shape: str | None = None
    expected_mm: dict[str, float] | None = None
    dims: dict[str, Any] | None = None
    missing: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)  # compare_dims, as dicts
    path: str = ""
    rounds: int = 0
    confidence: float | None = None
    level: str | None = None
    cost_usd: float = 0.0
    llm_calls: int = 0
    seconds: float = 0.0
    fixture: bool = True
    own_site: bool = False  # the size came from research on the store's own site

    @property
    def complete(self) -> bool:
        return bool(self.dims) and not self.missing

    @property
    def wrong(self) -> bool:
        """A complete Fit Box that isn't within 5% of the verified size (or has the wrong shape)."""
        return self.scored and self.complete and not self.within(5)

    @property
    def scored(self) -> bool:
        return self.expected_mm is not None and self.status == "ok"

    @property
    def worst_pct(self) -> float | None:
        """The largest error in % over the verified sides; None if the Fit Box is incomplete, a verified
        side wasn't found, or the shape is wrong."""
        if not self.scored or not self.rows or not self.dims or self.missing:
            return None
        if self.dims.get("shape") != self.expected_shape or any(r["found_mm"] is None for r in self.rows):
            return None
        return max(abs(r["error_pct"]) for r in self.rows)

    def within(self, pct: float) -> bool:
        return self.worst_pct is not None and self.worst_pct <= pct


def error_rows(dims: Mapping[str, Any] | None, shape: str, expected: Mapping[str, float]) -> list[dict[str, Any]]:
    def row(e: DimError) -> dict[str, Any]:
        return {"name": e.name, "expected_mm": e.expected_mm, "found_mm": e.found_mm,
                "error_mm": e.error_mm, "error_pct": e.error_pct}
    return [row(e) for e in compare_dims(dims, shape, expected)]


def path_taken(chosen_methods: Iterable[str], node_cost: Mapping[str, float], rounds: int) -> str:
    """Where the size came from, then the AI steps that ran: 'JSON-LD', 'research (AI: Haiku, research ×2, judge)'."""
    methods = list(chosen_methods)
    sources = list(dict.fromkeys(PAGE_METHODS.get(m, m) for m in methods if m != "research"))
    if "research" in methods:
        sources.append("research")
    steps = []
    if node_cost.get("parse_structured", 0) > 0:
        steps.append("Haiku")
    if node_cost.get("research_agent", 0) > 0:
        steps.append("research" + (f" ×{rounds}" if rounds > 1 else ""))
    if node_cost.get("verifier", 0) > 0:
        steps.append("judge")
    found = " + ".join(sources) or "nothing"
    return f"{found} (AI: {', '.join(steps)})" if steps else found


# --- totals ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Totals:
    scans: int
    scored: int
    within: dict[float, int]
    total_cost: float
    no_ai: int
    skipped: int
    errors: int
    not_found: int = 0  # scored scans without a complete Fit Box
    wrong: tuple[str, ...] = ()  # scored scans with a complete but wrong Fit Box
    own_site: int = 0
    correct_own_site: int = 0  # within 5%, read by research from the store's own page
    correct_other_site: int = 0  # within 5%, from another site (or the page rules)

    @property
    def avg_cost(self) -> float:
        return self.total_cost / self.scans if self.scans else 0.0

    def share(self, n: int, of: int) -> str:
        return f"{n}/{of} ({100 * n / of:.0f}%)" if of else "–"


def totals(results: Sequence[ScanResult]) -> Totals:
    ran = [r for r in results if r.status != "skipped"]
    scored = [r for r in ran if r.scored]
    return Totals(
        scans=len(ran),
        scored=len(scored),
        within={pct: sum(r.within(pct) for r in scored) for pct in WITHIN},
        total_cost=round(sum(r.cost_usd for r in ran), 6),
        no_ai=sum(r.llm_calls == 0 for r in ran if r.status == "ok"),
        skipped=sum(r.status == "skipped" for r in results),
        errors=sum(r.status == "error" for r in results),
        not_found=sum(not r.complete for r in scored),
        wrong=tuple(r.name for r in scored if r.wrong),
        own_site=sum(r.own_site for r in ran),
        correct_own_site=sum(r.within(5.0) and r.own_site for r in scored),
        correct_other_site=sum(r.within(5.0) and not r.own_site for r in scored),
    )


# --- the report -------------------------------------------------------------------------------------------


def _mm(v: float | None) -> str:
    return "–" if v is None else f"{round(v, 1):g}"


def expected_text(r: ScanResult) -> str:
    if r.expected_mm is None:
        return "not verified"
    label = {"width": "W", "depth": "D", "length": "L", "height": "H", "diameter": "Ø"}
    sides = " × ".join(f"{label.get(k, k)} {_mm(v)}" for k, v in r.expected_mm.items())
    return f"{sides} ({r.expected_shape})"


def found_text(r: ScanResult) -> str:
    if r.status != "ok":
        return r.status
    if not r.dims:
        return "nothing"
    if r.missing:
        sides = ", ".join(f"{k.removesuffix('_mm')} {_mm(v)}" for k, v in r.dims.items() if k != "shape")
        return f"{sides} (missing {', '.join(m.removesuffix('_mm') for m in r.missing)})"
    return describe_dims(r.dims)


def errors_text(r: ScanResult) -> str:
    if not r.scored:
        return "–"
    parts = []
    for row in r.rows:
        label = {"longer side": "L", "shorter side": "S", "height": "H", "diameter": "Ø"}.get(row["name"], row["name"])
        if row["found_mm"] is None:
            parts.append(f"{label} —")
        else:
            parts.append(f"{label} {row['error_mm']:+g} mm ({row['error_pct']:+g}%)")
    shape = "" if not r.dims or r.dims.get("shape") == r.expected_shape else f"shape {r.dims.get('shape')}; "
    return shape + ", ".join(parts)


def verdict(r: ScanResult) -> str:
    if not r.scored:
        return ""
    if r.within(2):
        return "✓ ≤2%"
    if r.within(5):
        return "≤5%"
    return "✗"


def wrong_lines(results: Sequence[ScanResult]) -> list[str]:
    out = []
    for r in results:
        if r.wrong:
            conf = "no confidence" if r.confidence is None else f"confidence {r.confidence:.2f} ({r.level})"
            out.append(f"- **{r.name}**: found {found_text(r)}, expected {expected_text(r)}; {errors_text(r)}; "
                       f"{conf}; path {r.path}")
    return out


def render_markdown(results: Sequence[ScanResult], day: str, max_usd: float, seconds: float, force: bool = False) -> str:
    t = totals(results)
    mode = " (research only: the page's sizes ignored, render_page off)" if force else ""
    lines = [
        f"# Evaluation run {day}{mode}",
        "",
        f"{t.scans} scans ({t.scored} with a verified size), {CONCURRENCY} at a time, cost limit ${max_usd:.2f}; "
        f"wall time {seconds:.0f} s. Stops at the confirm form; nothing published.",
        "",
        "## Totals",
        "",
        f"- Within 2% of the verified size: **{t.share(t.within[2.0], t.scored)}**",
        f"- Within 5%: **{t.share(t.within[5.0], t.scored)}**",
        f"- Not found (no complete Fit Box): {t.share(t.not_found, t.scored)}",
        f"- Wrong (a complete Fit Box more than 5% off, or the wrong shape): {t.share(len(t.wrong), t.scored)}",
        f"- Scans with no AI call: {t.share(t.no_ai, t.scans)}",
        f"- Average cost per scan: ${t.avg_cost:.4f}",
        f"- Total cost: ${t.total_cost:.4f}",
    ]
    if force:
        lines += [
            f"- Correct (within 5%) from the store's own page: {t.share(t.correct_own_site, t.scored)}",
            f"- Correct (within 5%) from another site: {t.share(t.correct_other_site, t.scored)}",
            f"- Answers read from the store's own site, right or wrong: {t.share(t.own_site, t.scans)}",
        ]
    if t.skipped:
        lines.append(f"- Skipped (cost limit reached): {t.skipped}")
    if t.errors:
        lines.append(f"- Errors: {t.errors}")
    lines += [
        "",
        "Within N% means a complete Fit Box with the right shape, and no verified side off by more than N%. "
        "Horizontal sides are compared longer to longer, shorter to shorter (L, S); H is height, Ø diameter.",
        "",
        "## Per URL",
        "",
        "| # | Fixture | Expected (mm) | Found | Error per side | | Path | Rounds | Confidence | Cost | Time |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(results, 1):
        conf = "–" if r.confidence is None else f"{r.confidence:.2f} ({r.level})"
        name = r.name if r.fixture else f"{r.name} (live)"
        name += " (store's own site)" if r.own_site else ""
        lines.append(
            f"| {i} | {name} | {expected_text(r)} | {found_text(r)} | {errors_text(r)} | {verdict(r)} | {r.path} | "
            f"{r.rounds} | {conf} | ${r.cost_usd:.4f} | {r.seconds:.1f} s |"
        )
    if wrong := wrong_lines(results):
        lines += ["", "## Wrong answers", ""] + wrong
    failures = [r for r in results if r.error]
    if failures:
        lines += ["", "## Errors", ""] + [f"- {r.name}: {r.error}" for r in failures]
    return "\n".join(lines) + "\n"


def result_path(day: str, suffix: str = ".md") -> Path:
    """eval/results/<date>.md, or <date>-2.md, -3, ... when that exists."""
    path, n = RESULTS / f"{day}{suffix}", 2
    while path.exists():
        path, n = RESULTS / f"{day}-{n}{suffix}", n + 1
    return path


# --- running the graph -----------------------------------------------------------------------------------


class Runner:
    def __init__(self, client: Any, max_usd: float, force: bool = False) -> None:
        from app.tools.fixtures import FixtureLibrary

        self.client = client
        self.max_usd = max_usd
        self.force = force
        self.library = FixtureLibrary()
        self.spent = 0.0
        self.semaphore = asyncio.Semaphore(CONCURRENCY)

    async def run(self, item: EvalUrl, expected: Mapping[str, Any]) -> ScanResult:
        truth = verified(expected, item.name)
        result = ScanResult(item.name, item.url, expected_shape=truth and truth["shape"],
                            expected_mm=truth and dict(truth["dims_mm"]))
        async with self.semaphore:
            if self.spent >= self.max_usd:
                result.status = "skipped"
                return result
            started = time.perf_counter()
            try:
                await self._scan(item, result)
            except Exception as exc:  # one bad URL must not stop the run
                result.status, result.error = "error", f"{type(exc).__name__}: {exc}"[:300]
            result.seconds = round(time.perf_counter() - started, 1)
            self.spent += result.cost_usd
        if truth:
            result.rows = error_rows(result.dims, truth["shape"], truth["dims_mm"])
        print(f"  {item.name}: {found_text(result)}  {verdict(result)}  ${result.cost_usd:.4f}  {result.seconds} s", flush=True)
        return result

    async def _scan(self, item: EvalUrl, result: ScanResult) -> None:
        from langgraph.checkpoint.memory import InMemorySaver

        from app.budget.scan import ScanCaps
        from app.graph.build import RUN_OPTIONS, compile_graph
        from app.graph.context import ScanContext
        from app.graph.nodes.parse import parse_without_dims
        from app.llm.claude import Claude
        from app.llm.extract import extract_dimensions
        from app.llm.research import research_dimensions
        from app.observability.trace import trace_from_custom
        from app.tools.safe_fetch import safe_fetch
        from app.tools.urls import canonical_url, domain_of
        from app.verify.judge import Judge

        claude = Claude(self.client)
        has_fixture = self.library.find(item.url) is not None
        result.fixture = has_fixture

        async def no_upload(path: str, data: bytes) -> str:
            raise AssertionError("evaluation stops at the confirm form")

        async def no_save(scan: Any) -> None:
            raise AssertionError("evaluation stops at the confirm form")

        context = ScanContext(
            fetch=self.library.fetch if has_fixture else safe_fetch,
            upload_glb=no_upload, save_result=no_save, caps=ScanCaps(),
            extract_with_llm=lambda text, timeout_s: extract_dimensions(claude, text, timeout_s),
            render=self._render(item.url) if has_fixture and not self.force else None,
            research=lambda request, on_event: research_dimensions(claude, request, on_event),
            judge=Judge(claude),
        )
        scan_id = f"eval-{item.name}"
        start = {"scan_id": scan_id, "url": item.url, "canonical_url": canonical_url(item.url),
                 "research_rounds": 0, "llm_allowed": True}
        config = {"configurable": {"thread_id": scan_id}}
        graph = compile_graph(InMemorySaver(), parse_without_dims) if self.force else compile_graph(InMemorySaver())
        node_cost: dict[str, float] = {}
        pause: dict[str, Any] | None = None
        async for part in graph.astream(start, config, context=context, **RUN_OPTIONS):
            if part["type"] == "custom" and (trace := trace_from_custom(part["data"])):
                if trace.get("cost_usd_estimate"):
                    node_cost[trace["node"]] = node_cost.get(trace["node"], 0.0) + float(trace["cost_usd_estimate"])
            elif part["type"] == "updates" and "__interrupt__" in part["data"]:
                pause = part["data"]["__interrupt__"][0].value
        state = (await graph.aget_state(config)).values
        usage = state.get("usage") or {}
        result.cost_usd = float(usage.get("cost_usd", 0.0))
        result.llm_calls = int(usage.get("llm_calls", 0))
        result.rounds = int(state.get("research_rounds", 0))
        if pause is None:
            result.status, result.error = "error", "the run ended without reaching the confirm form"
            return
        result.dims, result.missing = pause.get("dims"), list(pause.get("missing") or [])
        result.confidence, result.level = pause.get("confidence"), pause.get("confidence_level")
        chosen = [c for c in pause.get("evidence") or [] if c.get("chosen")]
        result.path = path_taken([c["method"] for c in chosen], node_cost, result.rounds)
        result.own_site = any(
            c["method"] == "research" and domain_of(c["source_url"]) == domain_of(item.url) for c in chosen
        )

    def _render(self, url: str):
        """render_page backed by the fixture: its visible text, no browser, no request to the store."""
        from app.graph.ingest import analyse_page
        from app.tools.browser import RenderResult

        async def render(_: str) -> RenderResult:
            page = await self.library.fetch(url)
            text = analyse_page(page.html, page.url).text
            return RenderResult(url=page.url, status=page.status, html=page.html, text=text,
                                expanded=0, network_idle=True, duration_ms=0)

        return render


async def main(max_usd: float, only: Sequence[str], force: bool = False) -> None:
    from app.llm.claude import make_client

    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    urls = read_urls((EVAL / "urls.txt").read_text(encoding="utf-8"))
    if only:
        urls = [u for u in urls if u.name in only]
    expected = yaml.safe_load((FIXTURES / "expected.yaml").read_text(encoding="utf-8")) or {}
    if force:
        urls = [u for u in urls if verified(expected, u.name)]
    client = make_client(api_key(), None)
    runner = Runner(client, max_usd, force)
    mode = " (research only)" if force else ""
    print(f"Evaluating {len(urls)} URLs{mode}, {CONCURRENCY} at a time, cost limit ${max_usd:.2f}")
    started = time.perf_counter()
    try:
        results = list(await asyncio.gather(*(runner.run(u, expected) for u in urls)))
    finally:
        await client.close()
    seconds = time.perf_counter() - started

    day = date.today().isoformat()
    RESULTS.mkdir(parents=True, exist_ok=True)
    md = result_path(f"{day}-research" if force else day)
    md.write_text(render_markdown(results, day, max_usd, seconds, force), encoding="utf-8")
    md.with_suffix(".json").write_text(
        json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=1), encoding="utf-8")
    t = totals(results)
    split = f"correct from own page: {t.correct_own_site}, from another site: {t.correct_other_site}   " if force else ""
    print(f"\nWithin 2%: {t.share(t.within[2.0], t.scored)}   within 5%: {t.share(t.within[5.0], t.scored)}   "
          f"not found: {t.share(t.not_found, t.scored)}   wrong: {t.share(len(t.wrong), t.scored)}   {split}"
          f"no AI: {t.share(t.no_ai, t.scans)}   avg ${t.avg_cost:.4f}   total ${t.total_cost:.4f}")
    print(f"Report: {md}")


def api_key() -> str:
    """The key from the environment (uv's --env-file); never printed."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        sys.exit("ANTHROPIC_API_KEY is not set: run with  uv run --env-file .env python ...")
    return key


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # --help and results print arrows and ⌀
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--max-usd", type=float, default=1.00, help="no new scan starts once the run's cost passes this")
    parser.add_argument("--only", nargs="*", default=[], help="fixture names to run (default: all of eval/urls.txt)")
    parser.add_argument("--force-research", action="store_true",
                        help="ignore the pages' sizes and measure the research agent on every verified fixture")
    args = parser.parse_args()
    asyncio.run(main(args.max_usd, args.only, args.force_research))
