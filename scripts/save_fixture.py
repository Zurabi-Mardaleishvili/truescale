"""Save a product page as an evaluation fixture, fetched through safe_fetch.

Usage (PowerShell, from agent-service/):
    uv run python ../scripts/save_fixture.py <name> <url>
    uv run python ../scripts/save_fixture.py <name> <url> --offline

Writes eval/fixtures/<name>.html.gz (the raw HTML, scripts included, UTF-8)
and eval/fixtures/<name>.json.

--offline fetches nothing. It reads eval/fixtures/<name>.html if present
(a page saved from the browser with view-source: + Ctrl+S, used when a store
blocks the fetcher), compresses it to <name>.html.gz and deletes the .html;
otherwise it re-reads the existing <name>.html.gz (e.g. after a parser change).

The JSON's "expected" block is what the extractor finds. Hand-written fields
("verified", "truth_dimensions_mm", "notes") survive a re-run; "verified" is
reset to false, with a warning, if "expected" changes.
"""

import asyncio
import gzip
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))

from app.tools.jsonld import extract_product  # noqa: E402
from app.tools.safe_fetch import decode_html, safe_fetch  # noqa: E402
from app.tools.urls import canonical_url  # noqa: E402

FIXTURES = ROOT / "eval" / "fixtures"
KEPT_FIELDS = ("verified", "truth_dimensions_mm", "notes")


def write_gz(path: Path, html: str) -> None:
    """UTF-8, gzip with mtime=0 so the same page always gives the same bytes."""
    path.write_bytes(gzip.compress(html.encode("utf-8"), mtime=0))


def read_gz(path: Path) -> str:
    return gzip.decompress(path.read_bytes()).decode("utf-8")


async def _fetch(name: str, url: str) -> tuple[str, dict[str, str]]:
    result = await safe_fetch(url)
    if result.status != 200:
        raise SystemExit(f"HTTP {result.status} for {url}; not saved.")
    FIXTURES.mkdir(parents=True, exist_ok=True)
    write_gz(FIXTURES / f"{name}.html.gz", result.html)
    fetched = {"final_url": result.url, "source": "safe_fetch",
               "fetched_at": datetime.now(UTC).isoformat(timespec="seconds")}
    return result.html, fetched


def _read_offline(name: str, url: str) -> tuple[str, dict[str, str]]:
    plain, packed = FIXTURES / f"{name}.html", FIXTURES / f"{name}.html.gz"
    if plain.exists():  # a fresh browser save: convert it
        html = decode_html(plain.read_bytes(), "")
        write_gz(packed, html)
        plain.unlink()
        return html, {"final_url": url, "source": "browser (view-source)",
                      "fetched_at": datetime.now(UTC).isoformat(timespec="seconds")}
    if packed.exists():
        return read_gz(packed), {"final_url": url}
    raise SystemExit(f"Neither {plain.name} nor {packed.name} exists in {FIXTURES}.")


def _merge(old: dict[str, Any], new: dict[str, Any], offline: bool) -> dict[str, Any]:
    """Keep hand-written fields (and, offline, the original fetch details); flag changed results."""
    merged = dict(new)
    if offline:
        merged.update({k: old[k] for k in ("final_url", "source", "fetched_at") if k in old})
    for key in KEPT_FIELDS:
        if key in old:
            merged[key] = old[key]
    if old.get("expected") not in (None, new["expected"]) and merged.get("verified"):
        merged["verified"] = False
        print("WARNING: extractor output changed; 'verified' reset to false. Re-check it.")
    return merged


async def save(name: str, url: str, offline: bool = False) -> None:
    html, fetched = _read_offline(name, url) if offline else await _fetch(name, url)
    json_path = FIXTURES / f"{name}.json"
    old = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}
    final_url = fetched.get("final_url", url)
    product = extract_product(html, final_url)
    new = {
        "url": url,
        **fetched,
        "canonical_url": canonical_url(final_url),
        "verified": False,
        "expected": {
            "name": product.name,
            "identity": product.identity(),
            "dimensions_mm": {d.axis: d.value_mm for d in product.dimensions},
        },
    }
    meta = _merge(old, new, offline)
    json_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="")
    print(f"{name}: {len(html):,} chars, syntaxes {product.syntaxes}, verified {meta['verified']}")
    print(f"  name: {product.name}\n  identity: {product.identity()}")
    print(json.dumps([asdict(d) for d in product.dimensions], ensure_ascii=False, indent=1))
    if product.dimension_texts:
        print("  unparsed dimension texts:", product.dimension_texts)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--offline"]
    if len(args) != 2:
        raise SystemExit(__doc__)
    coro = save(args[0], args[1], offline="--offline" in sys.argv)
    asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
