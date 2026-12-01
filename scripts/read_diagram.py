"""Live check: read the sizes printed on product images with read_dimension_diagram (Sonnet vision).

Usage (PowerShell, from agent-service/):
    uv run --env-file .env python ../scripts/read_diagram.py https://cdn.example.com/desk-dimensions.png
    uv run --env-file .env python ../scripts/read_diagram.py ..\\eval\\diagrams\\sofa.jpg --product "Acme Nova 3-seat sofa"
    uv run --env-file .env python ../scripts/read_diagram.py IMAGE --expect width=1200,depth=600,height=750

Each argument is an image URL (downloaded through safe_fetch_bytes: SSRF guard,
https only) or a local file (read from disk). The image is downscaled to 1500 px
on its long edge and Sonnet is called once per image, for real. Prints what is
printed on the image, the candidates (method "diagram"), what the verifier would
say about the unit, the evidence quote, and the call's usage and estimated cost.

--expect compares the overall sizes with known values in mm (each side's error
in mm and %). Writes nothing to the database: the calls are not counted in
daily_usage. Needs only ANTHROPIC_API_KEY.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))

from app.llm.claude import Claude, UsageTracker, make_client, usage_line  # noqa: E402
from app.llm.diagram import DiagramError, DiagramReading, read_dimension_diagram, read_image  # noqa: E402
from app.verify.rules import quote_in_source, unit_assumed  # noqa: E402


def parse_expected(text: str | None) -> dict[str, float]:
    if not text:
        return {}
    pairs = (part.split("=", 1) for part in text.split(",") if part.strip())
    return {axis.strip(): float(value) for axis, value in pairs}


def show(reading: DiagramReading, expected: dict[str, float]) -> None:
    print(f"  dimension drawing: {'yes' if reading.is_drawing else 'no'}; shape {reading.shape}"
          f"{'; several variants' if reading.several_variants else ''}")
    print("  printed text:")
    for line in reading.text.splitlines() or ["(nothing)"]:
        print(f"    {line}")
    for c in reading.candidates:
        print(f"  candidate: {c['axis']:<8} {c['value_mm']:>8g} mm  (unit {c['unit']})")
    if reading.dropped:
        print(f"  dropped (value isn't the printed number): {'; '.join(reading.dropped)}")
    if reading.candidates:
        print(f"  evidence: {reading.evidence}  (in the printed text: {quote_in_source(reading.evidence, reading.text)})")
        if unit_assumed(reading.candidates[0], reading.text):
            print("  verifier: warning, the drawing prints no unit (the reader assumed one)")
    if reading.note:
        print(f"  reader's note: {reading.note}")
    found = {c["axis"]: c["value_mm"] for c in reading.candidates}
    for axis, want in expected.items():
        got = found.get(axis)
        if got is None:
            print(f"  expected {axis} {want:g} mm: not read")
        else:
            print(f"  expected {axis} {want:g} mm: read {got:g} mm, error {got - want:+g} mm ({(got - want) / want:+.1%})")


async def read_one(claude: Claude, source: str, product: str | None) -> DiagramReading:
    path = Path(source)
    if not source.lower().startswith(("http://", "https://")) and path.is_file():
        return await read_image(claude, path.resolve().as_uri(), path.read_bytes(), product, timeout_s=60)
    return await read_dimension_diagram(claude, source, product, timeout_s=60)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("images", nargs="+", help="image URLs or local files")
    parser.add_argument("--product", help="the product's name and model, to pick its sizes from a size table")
    parser.add_argument("--expect", help="known sizes in mm, e.g. width=1200,depth=600,height=750 (same for every image)")
    args = parser.parse_args()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is not set: run with uv run --env-file .env")

    tracker = UsageTracker()
    client = make_client(os.environ["ANTHROPIC_API_KEY"])
    claude = Claude(client, on_usage=[tracker.record])
    expected = parse_expected(args.expect)
    try:
        for source in args.images:
            print(f"\n{source}")
            calls_before = len(tracker.calls)
            try:
                show(await read_one(claude, source, args.product), expected)
            except (DiagramError, TimeoutError) as exc:
                print(f"  couldn't read it: {exc or type(exc).__name__}")
            if len(tracker.calls) > calls_before:
                print(f"  {usage_line(tracker.calls[-1])}")
    finally:
        await client.close()
    if tracker.calls:
        print(f"\nTotal: {usage_line(tracker.total())}")


if __name__ == "__main__":
    asyncio.run(main())
