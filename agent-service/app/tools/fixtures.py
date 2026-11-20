"""DEV_FIXTURES mode: serve saved store pages from eval/fixtures/ instead of the network.

For development and rehearsals without hitting stores (isurve.ge blocks after
one request). A URL matches a fixture when it equals the fixture's url,
final_url or canonical_url after canonicalization, with percent-encoding
undone (so a pasted Georgian path matches its encoded form). A fixture's
api_url (Shopify/WooCommerce product API) serves its saved <name>.api.json.
A URL without a fixture is never fetched: the scan falls back to manual entry.
"""

import gzip
import json
from pathlib import Path
from urllib.parse import unquote

from app.tools.safe_fetch import FetchError, FetchResult
from app.tools.urls import canonical_url

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "eval" / "fixtures"
FIXTURE_HEADER = "x-truescale-fixture"  # set on fixture results, so the trace can say so
URL_FIELDS = ("url", "final_url", "canonical_url")


def match_key(url: str) -> str:
    return unquote(canonical_url(url))


class NoFixture(FetchError):
    """DEV_FIXTURES is on and no fixture has this URL."""


class FixtureLibrary:
    def __init__(self, directory: Path = FIXTURES_DIR) -> None:
        self._dir = directory
        # key → (fixture name, url to report, file to serve)
        self._by_key: dict[str, tuple[str, str, Path]] = {}
        for meta_path in sorted(directory.glob("*.json")):
            page = directory / f"{meta_path.stem}.html.gz"
            if meta_path.name.endswith(".api.json") or not page.exists():
                continue
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            final_url = meta.get("final_url") or meta["url"]
            for field in URL_FIELDS:
                if meta.get(field):
                    self._by_key.setdefault(match_key(meta[field]), (meta_path.stem, final_url, page))
            api = directory / f"{meta_path.stem}.api.json"
            if meta.get("api_url") and api.exists():
                self._by_key.setdefault(match_key(meta["api_url"]), (meta_path.stem, meta["api_url"], api))

    def names(self) -> list[str]:
        return sorted({name for name, _, _ in self._by_key.values()})

    def find(self, url: str) -> str | None:
        hit = self._by_key.get(match_key(url))
        return hit[0] if hit else None

    async def fetch(self, url: str) -> FetchResult:
        """The same shape safe_fetch returns; raises NoFixture for unknown URLs."""
        hit = self._by_key.get(match_key(url))
        if hit is None:
            raise NoFixture("no saved fixture for this URL, and DEV_FIXTURES is on")
        name, final_url, path = hit
        raw = path.read_bytes()
        body = gzip.decompress(raw) if path.suffix == ".gz" else raw
        return FetchResult(url=final_url, status=200, headers={FIXTURE_HEADER: name}, html=body.decode("utf-8"))
