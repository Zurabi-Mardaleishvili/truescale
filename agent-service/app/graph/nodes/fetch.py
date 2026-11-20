"""fetch_page: the user's URL through safe_fetch only (Playwright fallback comes later).

A page that can't be read doesn't fail the scan: the node warns and the
graph goes on to manual entry. Timeouts and 5xx get one more try; 429, 403
and 404 go straight to the fallback (app/graph/retry.py).

In DEV_FIXTURES mode the context's fetch serves saved pages instead.
"""

from typing import Any

from langgraph.runtime import Runtime

from app.graph.context import ScanContext
from app.graph.retry import STORE_FETCH_ATTEMPTS, RetryableStatus, is_retryable_store_fetch, server_error, with_retries
from app.graph.state import ScanState
from app.observability.trace import emit, retry_reporter, traced
from app.safety.ssrf import BlockedURL
from app.tools.fixtures import FIXTURE_HEADER
from app.tools.safe_fetch import FetchError, FetchResult
from app.tools.urls import domain_of

NODE = "fetch_page"
MANUAL_HINT = "You can enter the dimensions yourself."


def size_text(n_bytes: int) -> str:
    return f"{n_bytes} bytes" if n_bytes < 1024 else f"{n_bytes // 1024} KB"


def status_text(status: int) -> str:
    return "HTTP 429 (rate limited)" if status == 429 else f"HTTP {status}"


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


@traced(NODE, "Fetching the product page")
async def fetch_page(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    url = state["url"]
    writer = runtime.stream_writer
    emit(writer, NODE, "tool_call", f"Fetching {domain_of(url)}")
    try:
        result = await fetch_store_url(runtime, url)
    except (FetchError, BlockedURL, RetryableStatus) as exc:
        emit(writer, NODE, "warning", f"Couldn't read the page ({exc}). {MANUAL_HINT}")
        return {"page": {"url": url, "status": getattr(exc, "status", None)}}

    host = domain_of(result.url)
    if not 200 <= result.status < 300:
        emit(writer, NODE, "warning", f"{host} answered {status_text(result.status)}. {MANUAL_HINT}")
        return {"page": {"url": result.url, "status": result.status}}

    size = size_text(len(result.html.encode("utf-8")))
    source = f"fixture {fixture}" if (fixture := result.headers.get(FIXTURE_HEADER)) else host
    emit(writer, NODE, "tool_result", f"Got {size} from {source} (HTTP {result.status})")
    return {"page": {"url": result.url, "status": result.status, "html": result.html}}
