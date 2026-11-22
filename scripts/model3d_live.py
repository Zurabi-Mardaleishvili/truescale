"""Live test of the auto 3D model: one fixture, end to end, on the real Hugging Face Space.

Usage (PowerShell, from agent-service/):
    uv run --env-file .env python ..\\scripts\\model3d_live.py <fixture> [--haiku]

Reads the fixture's saved page (eval/fixtures/<fixture>.html.gz) for its photos,
downloads up to 4 of them from the store's CDN (so don't use the isurve fixtures:
isurve.ge blocks after one request), picks one (the heuristic; --haiku asks Haiku),
generates the model on MODEL3D_SPACE with HF_TOKEN, and scales it to the size in
eval/fixtures/expected.yaml. Writes eval/results/<fixture>.glb (scaled) and
<fixture>.raw.glb (before scaling), and prints the time per step, the stretch per
axis and the file size. Nothing is uploaded and no database is used.

Each run uses about 1-2 minutes of the account's daily ZeroGPU quota (5 minutes free).
"""

import argparse
import asyncio
import gzip
import os
import sys
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))

from app.config import DEFAULT_MODEL3D_SPACE, DEFAULT_MODEL3D_TIMEOUT_S  # noqa: E402
from app.geometry.optimize_model import TARGET_BYTES, export_glb, face_count  # noqa: E402
from app.geometry.scale_model import STRETCH_MAX, STRETCH_WARN, ModelRejected, load_model, scale_to_dims  # noqa: E402
from app.graph.ingest import analyse_page  # noqa: E402
from app.graph.nodes.parse import primary_image  # noqa: E402
from app.model3d.photos import download_photos, pick_photo  # noqa: E402
from app.model3d.providers.base import ProviderError  # noqa: E402
from app.model3d.providers.hf_space import HFSpaceProvider  # noqa: E402
from app.tools.safe_fetch import make_client  # noqa: E402

FIXTURES = ROOT / "eval" / "fixtures"
RESULTS = ROOT / "eval" / "results"


def expected_dims(name: str) -> dict[str, Any]:
    entry = (yaml.safe_load((FIXTURES / "expected.yaml").read_text(encoding="utf-8")) or {}).get(name)
    if not entry or not entry.get("dims_mm"):
        sys.exit(f"No dims_mm for {name} in eval/fixtures/expected.yaml")
    mm = entry["dims_mm"]
    if entry["shape"] == "cylinder":
        return {"shape": "cylinder", "diameter_mm": mm["diameter"], "height_mm": mm["height"]}
    return {"shape": "box", "length_mm": mm["length"], "width_mm": mm["width"], "height_mm": mm["height"]}


def fixture_page(name: str) -> dict[str, Any]:
    path = FIXTURES / f"{name}.html.gz"
    if not path.exists():
        sys.exit(f"No fixture page {path.name}")
    meta = yaml.safe_load((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))  # JSON is valid YAML
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    product = analyse_page(html, meta.get("final_url") or meta["url"]).product
    return {"images": product.images[:8], "primary_image": primary_image(product.images, [])}


def claude_or_none(use_haiku: bool) -> Any:
    if not use_haiku:
        return None
    from app.llm.claude import Claude, make_client as make_anthropic

    return Claude(make_anthropic(os.environ["ANTHROPIC_API_KEY"], None))


class Clock:
    def __init__(self) -> None:
        self.start = self.last = time.perf_counter()
        self.steps: list[tuple[str, float]] = []

    def lap(self, step: str) -> None:
        now = time.perf_counter()
        self.steps.append((step, now - self.last))
        self.last = now
        print(f"  {step:<22} done at {now - self.start:6.1f} s")


async def run(name: str, use_haiku: bool) -> int:
    token = os.environ.get("HF_TOKEN", "").strip()
    if not token:
        print("HF_TOKEN is not set (run with --env-file .env)")
        return 2
    space = os.environ.get("MODEL3D_SPACE", "").strip() or DEFAULT_MODEL3D_SPACE
    timeout_s = int(os.environ.get("MODEL3D_TIMEOUT_S", "").strip() or DEFAULT_MODEL3D_TIMEOUT_S)
    dims = expected_dims(name)
    page = fixture_page(name)
    print(f"{name}: {len(page['images'])} photo URLs, target {dims}, space {space}, timeout {timeout_s} s")

    clock = Clock()
    async with make_client() as client:
        photos = await download_photos(page, client)
    clock.lap("download photos")
    if not photos:
        print("No usable photo (https, image, at least 512 px)")
        return 1
    chosen = await pick_photo(photos, claude_or_none(use_haiku), budget_ok=use_haiku)
    clock.lap("pick photo")
    print(f"  photo: {chosen.url}\n         {chosen.method}: {chosen.reason}")

    provider = HFSpaceProvider(space, token, timeout_s)
    try:
        glb = await provider.generate(chosen.data)
    except ProviderError as exc:
        clock.lap("generate (failed)")
        print(f"3D model unavailable: {exc.reason}")
        return 1
    clock.lap("generate on the Space")

    try:
        raw = await asyncio.to_thread(lambda: export_glb(load_model(glb)))
        clock.lap("optimise")
        scene, stretch = await asyncio.to_thread(lambda: scale_to_dims(load_model(raw), dims))
        data = await asyncio.to_thread(export_glb, scene)
        clock.lap("scale and export")
    except ModelRejected as exc:
        print(f"Model refused: {exc}")
        return 1

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.raw.glb").write_bytes(raw)
    out = RESULTS / f"{name}.glb"
    out.write_bytes(data)

    total = time.perf_counter() - clock.start
    verdict = "refused" if stretch.max > STRETCH_MAX else "warning" if stretch.max > STRETCH_WARN else "ok"
    print()
    print(f"Time:     {total:.1f} s in total")
    for step, seconds in clock.steps:
        print(f"          {step:<22} {seconds:6.1f} s")
    print(f"Stretch:  x {stretch.x:.1%}  y {stretch.y:.1%}  z {stretch.z:.1%}  ({verdict}; warn > 15%, refuse > 25%)")
    size_note = "under" if len(data) <= TARGET_BYTES else "OVER"
    print(f"Size:     {len(data) / 1_048_576:.2f} MB ({size_note} the 5 MB target), {face_count(scene):,} faces")
    print(f"Space:    {len(glb) / 1_048_576:.2f} MB as generated")
    print(f"Written:  {out}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("fixture", help="a name in eval/fixtures, e.g. ikea_lack_side_table")
    parser.add_argument("--haiku", action="store_true", help="let Haiku pick the photo (one cheap call)")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.fixture, args.haiku)))


if __name__ == "__main__":
    main()
