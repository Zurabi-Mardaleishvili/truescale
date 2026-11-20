"""What the graph's nodes need from outside, passed per run as LangGraph context.

Nodes reach the network and the database only through ScanContext, so tests
run the real graph with fakes. `live_context` wires the real implementations.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypedDict

import httpx

from app.config import Settings
from app.graph.state import Dims
from app.llm.extract import extract_dimensions
from app.storage.supabase import upload_bytes
from app.tools.fixtures import FixtureLibrary
from app.tools.jsonld import Dimension
from app.tools.safe_fetch import FetchResult, safe_fetch

log = logging.getLogger(__name__)

FITBOX_BUCKET = "fitboxes"


class PublishedScan(TypedDict):
    scan_id: str
    canonical_url: str
    fitbox_url: str
    confirmed: Dims
    identifier: str | None  # gtin, mpn, model or sku
    title: str | None
    source_method: str  # json-ld | microdata | user
    source_url: str | None


@dataclass(frozen=True)
class ScanContext:
    fetch: Callable[[str], Awaitable[FetchResult]]
    upload_glb: Callable[[str, bytes], Awaitable[str]]  # (path in bucket, bytes) -> public URL
    save_result: Callable[[PublishedScan], Awaitable[None]]
    # Haiku extraction from page text, used only when the rules find nothing (a stub for now).
    extract_with_llm: Callable[[str], Awaitable[list[Dimension]]] = extract_dimensions


def live_context(
    http: httpx.AsyncClient,
    settings: Settings,
    save_result: Callable[[PublishedScan], Awaitable[None]],
) -> ScanContext:
    async def upload_glb(path: str, data: bytes) -> str:
        return await upload_bytes(
            http, settings.supabase_url, settings.supabase_secret_key, FITBOX_BUCKET, path, data
        )

    fetch: Callable[[str], Awaitable[FetchResult]] = safe_fetch
    if settings.dev_fixtures:
        library = FixtureLibrary()
        log.warning("DEV_FIXTURES is on: store pages come from eval/fixtures (%s)", ", ".join(library.names()))
        fetch = library.fetch
    return ScanContext(fetch=fetch, upload_glb=upload_glb, save_result=save_result)
