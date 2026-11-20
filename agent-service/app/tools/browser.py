"""Headless Chromium for pages that need JavaScript (plan sections 3.2, 3.3 and 3.7).

Event loops (CLAUDE.md): the server runs on a SelectorEventLoop, because
async psycopg can't use the ProactorEventLoop, while Playwright needs the
ProactorEventLoop to start Chromium. All Playwright work therefore goes
through `browser_loop.run(...)`, which runs it on a Proactor loop in a
background thread and awaits the result from the server's loop. `render_page`
does that for you; never call `Renderer` methods from the server loop.

One Chromium is started on first use and reused; each render gets a fresh
context (no cookies shared between scans), closed afterwards. The lifespan
calls `shutdown_browser()`.

SSRF (app/safety/browser_proxy.py): every connection Chromium makes goes
through a guarded proxy that resolves and checks the host and connects only
to the checked address (this covers redirects, sub-requests, WebSockets and
DNS rebinding). Route interception adds cheap early checks: http(s) only, no
internal address literals, no navigating away from the product page, and no
images, media or fonts (not needed for text, and slow).
"""

import asyncio
import contextlib
import ipaddress
import logging
import sys
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from playwright.async_api import Browser, Page, Playwright, Route, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from app.safety.browser_proxy import REFUSED_HEADER, GuardedProxy
from app.safety.ssrf import ALLOWED_SCHEMES, is_blocked_ip
from app.tools.safe_fetch import DEFAULT_HEADERS, MAX_BYTES, FetchError, FetchTimeout

log = logging.getLogger(__name__)
T = TypeVar("T")

NETWORK_IDLE_S = 20.0  # the whole load: navigation plus waiting for the network to go quiet
EXPAND_SETTLE_S = 3.0  # after clicking tabs and accordions
TOTAL_S = 35.0  # hard cap for one render, browser start included
MAX_CONCURRENT = 2
SKIPPED_RESOURCES = frozenset({"image", "media", "font"})
MAX_EXPAND_CLICKS = 12
# Tab and accordion titles that hide specifications (lowercase, matched as substrings).
EXPAND_WORDS = (
    "specification", "specs", "dimension", "measurement", "details", "characteristic", "technical",
    "additional information", "product information", "size",
    "характеристик", "размер", "параметр", "габарит", "описание",
    "მახასიათებ", "ზომ", "დეტალ", "პარამეტრ", "აღწერ",
)
LAUNCH_ARGS = [
    # WebRTC could reach internal addresses over UDP, which the proxy doesn't see.
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
]

_EXPAND_JS = """
(args) => {
  const [words, maxClicks] = args;
  let opened = 0;
  for (const d of document.querySelectorAll('details:not([open])')) { d.open = true; opened++; }
  const candidates = document.querySelectorAll(
    'button, [role="tab"], [role="button"], [aria-expanded="false"], [data-toggle], [data-bs-toggle], a[href^="#"]'
  );
  let clicks = 0;
  for (const el of candidates) {
    if (clicks >= maxClicks) break;
    if (el.closest('summary')) continue;  // <details> are already open: a click would close them
    const text = (el.innerText || el.textContent || '').trim().toLowerCase();
    if (!text || text.length > 60 || !words.some(w => text.includes(w))) continue;
    if (el.getAttribute('aria-expanded') === 'true' || el.getAttribute('aria-selected') === 'true') continue;
    try { el.click(); clicks++; } catch (e) {}
  }
  return opened + clicks;
}
"""


class RenderError(FetchError):
    """The page couldn't be rendered (navigation failed, blocked by the SSRF guard)."""


class RenderTimeout(RenderError, FetchTimeout):
    """The page didn't load in time: a store-fetch timeout, so worth one more try."""


@dataclass(frozen=True)
class RenderResult:
    url: str  # final URL
    status: int | None  # HTTP status of the main document
    html: str  # the rendered DOM, after expanding tabs
    text: str  # what a visitor sees (document.body.innerText)
    expanded: int  # tabs, accordions and <details> opened
    network_idle: bool  # False when the 20 s limit hit before the network went quiet
    duration_ms: int


# --- the browser loop (task 0) -------------------------------------------------------


def _new_browser_loop() -> asyncio.AbstractEventLoop:
    if sys.platform == "win32":
        return asyncio.ProactorEventLoop()
    return asyncio.new_event_loop()


class BrowserLoop:
    """An event loop in a background thread, started on first use."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _ensure_started(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = _new_browser_loop()
                thread = threading.Thread(target=loop.run_forever, name="playwright-loop", daemon=True)
                thread.start()
                self._loop, self._thread = loop, thread
            return self._loop

    @property
    def started(self) -> bool:
        return self._loop is not None

    async def run(self, make_coro: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Run `make_coro()` on the browser loop and wait for its result."""
        loop = self._ensure_started()
        future = asyncio.run_coroutine_threadsafe(make_coro(), loop)
        return await asyncio.wrap_future(future)

    def stop(self) -> None:
        with self._lock:
            if self._loop is None or self._thread is None:
                return
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5)
            self._loop.close()
            self._loop, self._thread = None, None


browser_loop = BrowserLoop()


async def launch_chromium_once() -> None:
    """Start and close headless Chromium. Must run on the browser loop."""
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        await browser.close()


# --- route checks ---------------------------------------------------------------------


def early_block_reason(url: str) -> str | None:
    """Why a request is refused before it leaves the browser (the proxy checks DNS later), or None."""
    scheme, _, rest = url.partition("://")
    if scheme.lower() not in ALLOWED_SCHEMES:
        return f"scheme {scheme!r}"
    host = rest.split("/", 1)[0].rsplit("@", 1)[-1]
    host = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return "localhost"
    with contextlib.suppress(ValueError):
        if is_blocked_ip(ipaddress.ip_address(host)):
            return f"internal address {host}"
    return None


# --- the renderer (runs on the browser loop only) --------------------------------------


class Renderer:
    def __init__(self, proxy: GuardedProxy | None = None) -> None:
        self._proxy = proxy or GuardedProxy()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._semaphore: asyncio.Semaphore | None = None
        self._start_lock: asyncio.Lock | None = None

    async def _ensure_browser(self) -> Browser:
        self._start_lock = self._start_lock or asyncio.Lock()
        async with self._start_lock:
            if self._browser is None or not self._browser.is_connected():
                proxy_url = await self._proxy.start() if self._playwright is None else self._proxy.url
                self._playwright = self._playwright or await async_playwright().start()
                # "<-loopback>" removes Chromium's built-in proxy bypass for localhost.
                self._browser = await self._playwright.chromium.launch(
                    headless=True,
                    proxy={"server": proxy_url, "bypass": "<-loopback>"},
                    args=LAUNCH_ARGS,
                )
                log.info("Chromium started (proxy %s)", proxy_url)
            return self._browser

    async def render(self, url: str, network_idle_s: float = NETWORK_IDLE_S) -> RenderResult:
        if reason := early_block_reason(url):
            raise RenderError(f"blocked: {reason}")
        self._semaphore = self._semaphore or asyncio.Semaphore(MAX_CONCURRENT)
        async with self._semaphore:
            try:
                async with asyncio.timeout(TOTAL_S):
                    return await self._render(url, network_idle_s)
            except TimeoutError:
                raise RenderTimeout(f"the page took longer than {TOTAL_S:.0f} s in the browser") from None

    async def _render(self, url: str, network_idle_s: float) -> RenderResult:
        started = time.monotonic()
        browser = await self._ensure_browser()
        context = await browser.new_context(
            user_agent=DEFAULT_HEADERS["User-Agent"],
            locale="ka-GE",
            extra_http_headers={"Accept-Language": DEFAULT_HEADERS["Accept-Language"]},
            viewport={"width": 1366, "height": 900},
            service_workers="block",
            accept_downloads=False,
        )
        try:
            page = await context.new_page()
            context.on("page", lambda popup: asyncio.ensure_future(popup.close()) if popup != page else None)
            state = {"loaded": False}
            await context.route("**/*", lambda route: self._check(route, page, state))
            status, idle = await self._load(page, url, network_idle_s)
            state["loaded"] = True  # from now on, the main frame may not navigate away
            expanded = await self._expand(page)
            html = (await page.content())[:MAX_BYTES]
            text = await page.inner_text("body") if await page.query_selector("body") else ""
            return RenderResult(page.url, status, html, text, expanded, idle, int((time.monotonic() - started) * 1000))
        except PlaywrightTimeout:
            raise RenderTimeout(f"the page didn't load in {network_idle_s:.0f} s") from None
        except PlaywrightError as exc:
            raise RenderError(_short(exc)) from None
        finally:
            with contextlib.suppress(Exception):
                await context.close()

    async def _check(self, route: Route, page: Page, state: dict[str, bool]) -> None:
        request = route.request
        if request.resource_type in SKIPPED_RESOURCES:
            await route.abort()
            return
        if reason := early_block_reason(request.url):
            log.info("browser blocked %s: %s", request.url[:120], reason)
            await route.abort("blockedbyclient")
            return
        if state["loaded"] and request.is_navigation_request() and request.frame == page.main_frame:
            await route.abort("blockedbyclient")  # a clicked tab must not take us off the product page
            return
        await route.continue_()

    async def _load(self, page: Page, url: str, network_idle_s: float) -> tuple[int | None, bool]:
        deadline = time.monotonic() + network_idle_s
        response = await page.goto(url, wait_until="domcontentloaded", timeout=network_idle_s * 1000)
        if response is not None and REFUSED_HEADER.lower() in response.headers:
            raise RenderError("blocked by the SSRF guard (a redirect to a non-public address or port)")
        status = response.status if response else None
        remaining = max(0.5, deadline - time.monotonic())
        try:
            await page.wait_for_load_state("networkidle", timeout=remaining * 1000)
            return status, True
        except PlaywrightTimeout:
            return status, False  # busy pages (chat widgets, analytics) never go quiet: use what loaded

    async def _expand(self, page: Page) -> int:
        try:
            count = int(await page.evaluate(_EXPAND_JS, [list(EXPAND_WORDS), MAX_EXPAND_CLICKS]))
        except PlaywrightError:
            return 0
        if count:
            with contextlib.suppress(PlaywrightTimeout):
                await page.wait_for_load_state("networkidle", timeout=EXPAND_SETTLE_S * 1000)
        return count

    async def close(self) -> None:
        if self._browser is not None:
            with contextlib.suppress(Exception):
                await self._browser.close()
        if self._playwright is not None:
            with contextlib.suppress(Exception):
                await self._playwright.stop()
        await self._proxy.close()
        self._browser = self._playwright = None
        # Bound to this loop; a restarted browser loop creates new ones.
        self._semaphore = self._start_lock = None


def _short(exc: Exception) -> str:
    return str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__


renderer = Renderer()


async def render_page(url: str) -> RenderResult:
    """Render `url` in headless Chromium, from the server loop. Raises RenderError."""
    return await browser_loop.run(lambda: renderer.render(url))


async def shutdown_browser() -> None:
    """Close Chromium and stop the browser loop (FastAPI lifespan)."""
    if browser_loop.started:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(browser_loop.run(renderer.close), 10)
    browser_loop.stop()
