"""Live check: one Haiku extraction on a saved fixture, printing what it found and its usage.

Usage (PowerShell, from agent-service/):
    uv run --env-file .env python ../scripts/haiku_extract.py isurve_wardrobe_is0012

Reads eval/fixtures/<name>.html.gz (nothing is fetched from the store), takes
the page text the pipeline would give Haiku, and runs app/llm/extract.py
against the real API: one call, or two if the first answer fails validation.
Needs only ANTHROPIC_API_KEY; writes nothing to the database, so this call
is not counted in daily_usage. Costs are estimates from the price table in
app/config.py. Run it twice within 5 minutes to see the prompt cache.
With LANGSMITH_TRACING=true in .env the call is also traced to LangSmith,
secrets scrubbed, like the backend's.
"""

import asyncio
import gzip
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))

from app.config import parse_bool  # noqa: E402
from app.graph.ingest import analyse_page  # noqa: E402
from app.observability.langsmith import env_secrets, setup_tracing  # noqa: E402
from app.llm.claude import Claude, UsageTracker, make_client, usage_line  # noqa: E402
from app.llm.extract import extract_dimensions, trim_for_llm  # noqa: E402

FIXTURES = ROOT / "eval" / "fixtures"
TIMEOUT_S = 60.0


def page_text(name: str) -> str:
    html_path, meta_path = FIXTURES / f"{name}.html.gz", FIXTURES / f"{name}.json"
    if not html_path.exists():
        names = sorted(p.name.removesuffix(".html.gz") for p in FIXTURES.glob("*.html.gz"))
        sys.exit(f"No fixture {name!r}. Saved fixtures: {', '.join(names)}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    html = gzip.decompress(html_path.read_bytes()).decode("utf-8")
    return analyse_page(html, meta.get("final_url") or meta["url"]).text


async def main(name: str) -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Georgian and Russian quotes
    text = page_text(name)
    print(f"Page text: {len(text)} characters, {len(trim_for_llm(text))} sent to Haiku")
    tracker = UsageTracker()
    tracer = setup_tracing(parse_bool("LANGSMITH_TRACING", os.environ.get("LANGSMITH_TRACING", "false")),
                           env_secrets(os.environ))
    client = make_client(api_key(), tracer)
    try:
        result = await extract_dimensions(Claude(client, on_usage=[tracker.record]), text, TIMEOUT_S)
    finally:
        await client.close()
        if tracer is not None:
            tracer.flush(5.0)
            print("Traced to LangSmith")

    for event in result.events:
        print(f"[{event.kind}] {event.summary}")
    print("\nDimensions:")
    for d in result.dimensions:
        packed = "  (packed size)" if d.packed else ""
        print(f"  {d.axis:<8} {d.value_mm:>9g} mm   “{d.raw}”{packed}")
    if not result.dimensions:
        print("  none")
    print("\nUsage:")
    for i, call in enumerate(tracker.calls, 1):
        print(f"  call {i}: {usage_line(call)}")
    if len(tracker.calls) > 1:
        print(f"  total:  {usage_line(tracker.total())}")


def api_key() -> str:
    """The key from the environment (uv's --env-file); never printed."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        sys.exit("ANTHROPIC_API_KEY is not set: run with  uv run --env-file .env python ...")
    return key


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1]))
