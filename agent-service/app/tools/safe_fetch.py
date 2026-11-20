"""Fetch a user-supplied product page safely (plan sections 3.2 and 11, step 2).

Every hop, including each redirect, goes through the SSRF guard. The body is
capped at 5 MB and the whole fetch, redirects included, at 15 seconds.
Non-2xx responses are returned, not raised: the caller decides what a 403
or 404 means (Playwright fallback, research agent).
"""

import asyncio
import re
from dataclasses import dataclass, field

import httpx

from app.safety.ssrf import GuardedNetworkBackend, GuardedTransport, Resolver, check_url, system_resolver

MAX_BYTES = 5 * 1024 * 1024
TOTAL_TIMEOUT_S = 15.0
MAX_REDIRECTS = 5
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ka,en;q=0.8,ru;q=0.6",
}

_META_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?\s*([A-Za-z0-9_\-]+)""", re.IGNORECASE)


class FetchError(Exception):
    """The page couldn't be fetched (too large, too slow, too many redirects, network)."""


class FetchTimeout(FetchError):
    """The fetch ran out of time: worth retrying (plan section 3.7)."""


@dataclass(frozen=True)
class FetchResult:
    url: str  # final URL, after redirects
    status: int
    headers: dict[str, str]
    html: str
    redirects: list[str] = field(default_factory=list)  # every URL before the final one


def _charset(content_type: str, body: bytes) -> str:
    match = re.search(r"charset=([\w\-]+)", content_type, re.IGNORECASE)
    if match:
        return match.group(1)
    sniffed = _META_CHARSET.search(body[:4096])
    return sniffed.group(1).decode("ascii") if sniffed else "utf-8"


def decode_html(body: bytes, content_type: str) -> str:
    charset = _charset(content_type, body)
    try:
        return body.decode(charset, errors="replace")
    except LookupError:  # unknown charset name
        return body.decode("utf-8", errors="replace")


async def _read_capped(response: httpx.Response) -> bytes:
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BYTES:
        raise FetchError(f"The page is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_BYTES:
            raise FetchError(f"The page is larger than {MAX_BYTES // (1024 * 1024)} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def _next_url(response: httpx.Response) -> httpx.URL | None:
    location = response.headers.get("location")
    if response.status_code not in REDIRECT_STATUSES or not location:
        return None
    return response.url.join(location)


async def _follow(client: httpx.AsyncClient, url: httpx.URL) -> FetchResult:
    redirects: list[str] = []
    for _ in range(MAX_REDIRECTS + 1):
        check_url(url)
        async with client.stream("GET", url) as response:
            next_url = _next_url(response)
            if next_url is None:
                body = await _read_capped(response)
                content_type = response.headers.get("content-type", "")
                return FetchResult(
                    url=str(response.url),
                    status=response.status_code,
                    headers=dict(response.headers),
                    html=decode_html(body, content_type),
                    redirects=redirects,
                )
        redirects.append(str(url))
        url = next_url
    raise FetchError(f"More than {MAX_REDIRECTS} redirects.")


def make_client(resolver: Resolver = system_resolver, backend: GuardedNetworkBackend | None = None) -> httpx.AsyncClient:
    transport = GuardedTransport(backend or GuardedNetworkBackend(resolver))
    return httpx.AsyncClient(
        transport=transport,
        headers=DEFAULT_HEADERS,
        follow_redirects=False,  # redirects are followed by hand, so each hop is checked
        trust_env=False,
        timeout=httpx.Timeout(TOTAL_TIMEOUT_S),
    )


async def safe_fetch(url: str, client: httpx.AsyncClient | None = None) -> FetchResult:
    """GET `url` with the SSRF guard on every hop. Raises BlockedURL or FetchError."""
    try:
        parsed = httpx.URL(url.strip())
    except httpx.InvalidURL:
        raise FetchError("That doesn't look like a valid URL.") from None
    own_client = client is None
    client = client or make_client()
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT_S):
            return await _follow(client, parsed)
    except (TimeoutError, httpx.TimeoutException):
        raise FetchTimeout(f"The page took longer than {TOTAL_TIMEOUT_S:.0f} s.") from None
    except httpx.HTTPError as exc:
        raise FetchError(f"Could not fetch the page: {type(exc).__name__}.") from None
    finally:
        if own_client:
            await client.aclose()
