"""Run Playwright on its own event loop, in a dedicated thread.

On Windows the server runs on a SelectorEventLoop, because async psycopg
can't use the ProactorEventLoop. Playwright needs the ProactorEventLoop to
start Chromium as a subprocess. All Playwright work therefore goes through
`browser_loop.run(...)`, which runs the coroutine on a Proactor loop in a
background thread and awaits the result from the server's loop.
"""

import asyncio
import sys
import threading
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from playwright.async_api import async_playwright

T = TypeVar("T")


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
