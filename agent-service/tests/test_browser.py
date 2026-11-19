import asyncio
import sys
import threading

import pytest

from app.tools.browser import BrowserLoop, launch_chromium_once


def run_on_selector_loop(coro):
    """Run like the server does: on a SelectorEventLoop."""
    return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)


@pytest.fixture
def browser_loop():
    loop = BrowserLoop()
    yield loop
    loop.stop()


async def _where_am_i() -> tuple[int, type]:
    return threading.get_ident(), type(asyncio.get_running_loop())


def test_runs_in_a_separate_thread(browser_loop):
    thread_id, _ = run_on_selector_loop(browser_loop.run(_where_am_i))
    assert thread_id != threading.get_ident()


@pytest.mark.skipif(sys.platform != "win32", reason="Proactor loop is Windows-only")
def test_uses_proactor_loop_on_windows(browser_loop):
    _, loop_type = run_on_selector_loop(browser_loop.run(_where_am_i))
    assert issubclass(loop_type, asyncio.ProactorEventLoop)


def test_propagates_exceptions(browser_loop):
    async def boom() -> None:
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        run_on_selector_loop(browser_loop.run(boom))


def test_stop_then_run_restarts(browser_loop):
    first, _ = run_on_selector_loop(browser_loop.run(_where_am_i))
    browser_loop.stop()
    second, _ = run_on_selector_loop(browser_loop.run(_where_am_i))
    assert first != second


def test_chromium_launches_from_selector_loop(browser_loop):
    # The real task-0 case: server on Selector, Chromium needs Proactor.
    run_on_selector_loop(browser_loop.run(launch_chromium_once))
