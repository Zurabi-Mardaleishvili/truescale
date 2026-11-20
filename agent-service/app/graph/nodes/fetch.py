"""fetch_page: the user's URL through safe_fetch, with a headless-browser fallback (plan 3.2, 3.7).

1. safe_fetch, with the store-fetch retry policy: timeouts and 5xx get one
   more try; 429, 403 and 404 are never retried with httpx (app/graph/retry.py).
2. Chromium (app/tools/browser.py), only if ENABLE_BROWSER, when the store
   answers 403 or 401 (bot protection) or the HTML is thin: little visible
   text and no JSON-LD (a page built by JavaScript). Never for 404 or 429,
   and never for a URL the SSRF guard blocked.

A page that can't be read doesn't fail the scan: the node warns and the
graph goes on to manual entry. In DEV_FIXTURES mode the context's fetch
serves saved pages and the browser is off.
"""

import asyncio
import re
from typing import Any

from langgraph.runtime import Runtime

from app.graph.context import ScanContext
from app.graph.retry import STORE_FETCH_ATTEMPTS, RetryableStatus, is_retryable_store_fetch, server_error, with_retries
from app.graph.state import ScanState
from app.observability.trace import StreamWriter, emit, retry_reporter, traced
from app.safety.ssrf import BlockedURL
from app.tools.browser import RenderResult
from app.tools.fixtures import FIXTURE_HEADER
from app.tools.page_text import visible_text
from app.tools.safe_fetch import FetchError, FetchResult
from app.tools.urls import domain_of

NODE = "fetch_page"
MANUAL_HINT = "You can enter the dimensions yourself."
BOT_WALL_STATUSES = frozenset({401, 403})  # rendered in the browser; 404 never is
THIN_TEXT_CHARS = 1500  # less visible text than this, and no JSON-LD: probably built by JavaScript
_JSON_LD = re.compile(r"""<script[^>]+type\s*=\s*["']?application/ld\+json""", re.IGNORECASE)


def size_text(n_bytes: int) -> str:
    return f"{n_bytes} bytes" if n_bytes < 1024 else f"{n_bytes // 1024} KB"


def status_text(status: int) -> str:
    return "HTTP 429 (rate limited)" if status == 429 else f"HTTP {status}"


def thin_reason(html: str) -> str | None:
    """Why the HTML looks like a JavaScript shell, or None. CPU-bound (parses the page)."""
    if _JSON_LD.search(html):
        return None
    chars = len(visible_text(html))
    return f"The page has only {chars} characters of text and no JSON-LD" if chars < THIN_TEXT_CHARS else None


async def _fetch_once(context: ScanContext, url: str) -> FetchResult:
    result = await context.fetch(url)
    if server_error(result.status):
        raise RetryableStatus(result.status)
    return result


async def fetch_store_url(runtime: Runtime[ScanContext], url: str, node: str = NODE) -> FetchResult:
    """A store URL through the context's fetch, with the store-fetch retry policy (CLAUDE.md)."""
    return await with_retries(
        lambda: _fetch_once(runtime.context, url),
        retry_reporter(runtime.stream_writer, node),
        attempts=STORE_FETCH_ATTEMPTS,
        retryable=is_retryable_store_fetch,
    )


async def _render_once(context: ScanContext, url: str) -> RenderResult:
    assert context.render is not None
    result = await context.render(url)
    if result.status is not None and server_error(result.status):
        raise RetryableStatus(result.status)
    return result


async def render_store_url(runtime: Runtime[ScanContext], url: str) -> RenderResult:
    """The page in Chromium, with the same store-fetch policy: timeouts and 5xx get one more try."""
    return await with_retries(
        lambda: _render_once(runtime.context, url),
        retry_reporter(runtime.stream_writer, NODE),
        attempts=STORE_FETCH_ATTEMPTS,
        retryable=is_retryable_store_fetch,
    )


def _page(url: str, status: int | None, html: str | None = None, rendered: bool = False) -> dict[str, Any]:
    page: dict[str, Any] = {"url": url, "status": status}
    if html is not None:
        page["html"] = html
    if rendered:
        page["rendered"] = True
    return page


async def _browser_fallback(
    runtime: Runtime[ScanContext], url: str, reason: str, fallback: dict[str, Any]
) -> dict[str, Any]:
    """Render `url`; on any failure return `fallback` (the httpx page, or a page without HTML)."""
    writer = runtime.stream_writer
    if runtime.context.render is None:
        if "html" not in fallback:
            emit(writer, NODE, "warning", f"{reason}, and browser rendering is off. {MANUAL_HINT}")
        return fallback
    emit(writer, NODE, "tool_call", f"{reason}; opening it in a headless browser")
    try:
        rendered = await render_store_url(runtime, url)
    except (FetchError, RetryableStatus) as exc:
        return _render_failed(writer, f"The browser couldn't load the page ({exc})", fallback)
    if rendered.status is not None and not 200 <= rendered.status < 300:
        return _render_failed(writer, f"In the browser too, the store answered {status_text(rendered.status)}", fallback)
    tabs = f", opened {rendered.expanded} tab{'s' if rendered.expanded != 1 else ''}" if rendered.expanded else ""
    idle = "" if rendered.network_idle else " (stopped waiting after 20 s)"
    emit(writer, NODE, "tool_result",
         f"Rendered {size_text(len(rendered.html.encode('utf-8')))} in the browser{tabs}{idle}",
         duration_ms=rendered.duration_ms)
    return _page(rendered.url, rendered.status, rendered.html, rendered=True)


def _render_failed(writer: StreamWriter, message: str, fallback: dict[str, Any]) -> dict[str, Any]:
    if "html" in fallback:
        emit(writer, NODE, "warning", f"{message}; using the page as fetched")
    else:
        emit(writer, NODE, "warning", f"{message}. {MANUAL_HINT}")
    return fallback


@traced(NODE, "Fetching the product page")
async def fetch_page(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    url = state["url"]
    writer = runtime.stream_writer
    emit(writer, NODE, "tool_call", f"Fetching {domain_of(url)}")
    try:
        result = await fetch_store_url(runtime, url)
    except (FetchError, BlockedURL, RetryableStatus) as exc:
        emit(writer, NODE, "warning", f"Couldn't read the page ({exc}). {MANUAL_HINT}")
        return {"page": _page(url, getattr(exc, "status", None))}

    host = domain_of(result.url)
    if result.status in BOT_WALL_STATUSES:
        reason = f"{host} answered {status_text(result.status)}"
        return {"page": await _browser_fallback(runtime, result.url, reason, _page(result.url, result.status))}
    if not 200 <= result.status < 300:
        emit(writer, NODE, "warning", f"{host} answered {status_text(result.status)}. {MANUAL_HINT}")
        return {"page": _page(result.url, result.status)}

    size = size_text(len(result.html.encode("utf-8")))
    source = f"fixture {fixture}" if (fixture := result.headers.get(FIXTURE_HEADER)) else host
    emit(writer, NODE, "tool_result", f"Got {size} from {source} (HTTP {result.status})")
    fetched = _page(result.url, result.status, result.html)
    if runtime.context.render is not None and (reason := await asyncio.to_thread(thin_reason, result.html)):
        return {"page": await _browser_fallback(runtime, result.url, reason, fetched)}
    return {"page": fetched}
