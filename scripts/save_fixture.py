"""Save a product page as an evaluation fixture, fetched through safe_fetch.

Usage (PowerShell, from agent-service/):
    uv run python ../scripts/save_fixture.py <name> <url>
    uv run python ../scripts/save_fixture.py <name> <url> --offline

Writes, in eval/fixtures/:
- <name>.html.gz: the raw HTML, scripts included, UTF-8;
- <name>.api.json: the Shopify or WooCommerce product API answer, only when the
  page is on one of those platforms and doesn't embed the product data itself
  (one extra request to the store);
- <name>.json: fetch details and "found", a snapshot of what the deterministic
  pipeline reads (platform → JSON-LD → regex). tests/test_fixtures.py checks
  that the pipeline still finds the same; re-run with --offline after a
  deliberate parser change to update it.
- a blank entry in eval/fixtures/expected.yaml for a new name. That file holds
  the hand-verified sizes and is only ever edited by hand after that.

--offline fetches nothing. It reads eval/fixtures/<name>.html if present (a
page saved from the browser with view-source: + Ctrl+S, for stores that block
the fetcher, like isurve.ge), compresses it to <name>.html.gz and deletes the
.html; otherwise it re-reads the existing <name>.html.gz (and <name>.api.json).
"""

import asyncio
import gzip
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))

from app.graph.ingest import analyse_page, offline_result  # noqa: E402
from app.tools.safe_fetch import decode_html, safe_fetch  # noqa: E402
from app.tools.urls import canonical_url  # noqa: E402

FIXTURES = ROOT / "eval" / "fixtures"
EXPECTED = FIXTURES / "expected.yaml"
KEPT_FETCH_FIELDS = ("final_url", "source", "fetched_at", "api_url", "api_status")


def write_gz(path: Path, html: str) -> None:
    """UTF-8, gzip with mtime=0 so the same page always gives the same bytes."""
    path.write_bytes(gzip.compress(html.encode("utf-8"), mtime=0))


def read_gz(path: Path) -> str:
    return gzip.decompress(path.read_bytes()).decode("utf-8")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


async def _fetch(name: str, url: str) -> tuple[str, dict[str, Any]]:
    result = await safe_fetch(url)
    if result.status != 200:
        raise SystemExit(f"HTTP {result.status} for {url}; not saved. Save it from the browser and use --offline.")
    FIXTURES.mkdir(parents=True, exist_ok=True)
    write_gz(FIXTURES / f"{name}.html.gz", result.html)
    return result.html, {"final_url": result.url, "source": "safe_fetch", "fetched_at": now()}


async def _fetch_api(name: str, api_url: str) -> dict[str, Any]:
    """The platform API answer, saved as <name>.api.json when it is JSON with HTTP 200."""
    try:
        result = await safe_fetch(api_url)
    except Exception as exc:  # recorded, not fatal: the page itself is saved
        return {"api_url": api_url, "api_status": f"error: {exc}"}
    if result.status == 200:
        try:
            payload = json.loads(result.html)
        except ValueError:
            return {"api_url": api_url, "api_status": "200, not JSON"}
        text = json.dumps(payload, ensure_ascii=False, indent=1) + "\n"
        (FIXTURES / f"{name}.api.json").write_text(text, encoding="utf-8", newline="")
    return {"api_url": api_url, "api_status": result.status}


def _read_offline(name: str, url: str) -> tuple[str, dict[str, Any]]:
    plain, packed = FIXTURES / f"{name}.html", FIXTURES / f"{name}.html.gz"
    if plain.exists():  # a fresh browser save: convert it
        html = decode_html(plain.read_bytes(), "")
        write_gz(packed, html)
        plain.unlink()
        return html, {"final_url": url, "source": "browser (view-source)", "fetched_at": now()}
    if packed.exists():
        return read_gz(packed), {"final_url": url}
    raise SystemExit(f"Neither {plain.name} nor {packed.name} exists in {FIXTURES}.")


def add_expected_entry(name: str, url: str) -> bool:
    """Append a blank entry for a new fixture; existing entries are never touched."""
    text = EXPECTED.read_text(encoding="utf-8") if EXPECTED.exists() else ""
    if name in (yaml.safe_load(text) or {}):
        return False
    entry = (
        f"\n{name}:\n"
        f"  url: {json.dumps(url)}\n"
        f"  shape:  # box or cylinder\n"
        f"  dims_mm: {{}}  # box: width, depth, height; cylinder: diameter, height\n"
        f"  verified: false\n"
        f'  notes: ""\n'
    )
    with EXPECTED.open("a", encoding="utf-8", newline="") as f:
        f.write(entry)
    return True


def _api_payload(name: str) -> Any:
    path = FIXTURES / f"{name}.api.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


async def save(name: str, url: str, offline: bool = False) -> None:
    html, fetched = _read_offline(name, url) if offline else await _fetch(name, url)
    json_path = FIXTURES / f"{name}.json"
    old = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}
    if offline:  # keep the original fetch details
        fetched = {**fetched, **{k: old[k] for k in KEPT_FETCH_FIELDS if k in old}}
    final_url = fetched.get("final_url", url)

    analysis = analyse_page(html, final_url)
    if not offline and analysis.platform and analysis.embedded is None:
        fetched.update(await _fetch_api(name, analysis.platform.api_url))

    meta = {"url": url, **fetched, "canonical_url": canonical_url(final_url),
            "found": offline_result(html, final_url, _api_payload(name))}
    if old.get("found") not in (None, meta["found"]):
        print("NOTE: the pipeline's result changed for this fixture; check the diff.")
    json_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="")
    added = add_expected_entry(name, url)
    print(f"{name}: {len(html):,} chars{', new expected.yaml entry' if added else ''}")
    print(json.dumps(meta["found"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--offline"]
    if len(args) != 2:
        raise SystemExit(__doc__)
    coro = save(args[0], args[1], offline="--offline" in sys.argv)
    asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
