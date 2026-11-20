"""Retry policies (app/graph/retry.py, on tenacity): what is retried, how often, what is reported."""

import asyncio

import pytest

from app.graph import retry
from app.graph.retry import RetryableStatus, is_retryable, is_retryable_store_fetch, with_retries
from app.storage.supabase import StorageError
from app.tools.browser import RenderError, RenderTimeout
from app.tools.safe_fetch import FetchError, FetchTimeout


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(retry, "BASE_DELAY_S", 0.0)


def run(errors: list[Exception], **kwargs) -> tuple[object, int, list[tuple[int, str]]]:
    calls = 0
    reported: list[tuple[int, str]] = []

    async def call():
        nonlocal calls
        calls += 1
        if errors:
            raise errors.pop(0)
        return "ok"

    async def main():
        return await with_retries(call, lambda n, e: reported.append((n, str(e))), **kwargs)

    try:
        result: object = asyncio.run(main())
    except Exception as exc:  # noqa: BLE001 - the test inspects it
        result = exc
    return result, calls, reported


@pytest.mark.parametrize("error, store, general", [
    (FetchTimeout("slow"), True, True),
    (RenderTimeout("slow in the browser"), True, True),
    (RetryableStatus(503), True, True),
    (RetryableStatus(429), False, True),  # CLAUDE.md: a store's 429 is never retried
    (StorageError("busy", status=429), False, True),
    (StorageError("gone", status=404), False, False),
    (StorageError("in transit", status=None), False, True),
    (RenderError("blocked by the SSRF guard"), False, False),
    (FetchError("too large"), False, False),
    (ValueError("bug"), False, False),
])
def test_policies(error, store, general):
    assert is_retryable_store_fetch(error) is store
    assert is_retryable(error) is general


def test_retries_then_succeeds_and_reports_each_retry():
    result, calls, reported = run([RetryableStatus(503), RetryableStatus(502)])
    assert (result, calls) == ("ok", 3)
    assert reported == [(1, "HTTP 503"), (2, "HTTP 502")]


def test_gives_up_after_the_last_attempt_with_the_last_error():
    result, calls, _ = run([FetchTimeout("a"), FetchTimeout("b"), FetchTimeout("c")], attempts=2,
                           retryable=is_retryable_store_fetch)
    assert calls == 2
    assert isinstance(result, FetchTimeout) and str(result) == "b"


def test_non_retryable_errors_are_raised_at_once():
    result, calls, reported = run([StorageError("forbidden", status=403)])
    assert calls == 1 and reported == []
    assert isinstance(result, StorageError)


def test_backoff_grows_with_jitter():
    for attempt, base in ((1, 0.5), (2, 1.0), (3, 2.0)):
        assert base * 0.5 <= retry.backoff_s(attempt, 0.5) <= base * 1.5
