"""Retries for the graph's network calls, with exponential backoff and jitter.

Store fetches (the user's page): only timeouts and 5xx, at most 2 attempts in
total. A 429 is never retried: stores like isurve.ge keep blocking, so the
scan goes straight to the fallback path. This overrides plan section 3.7 for
store fetches (see CLAUDE.md).

Everything else (Supabase Storage uploads): timeouts, 429 and 5xx, at most 3
attempts, as plan section 3.7 says. 403 and 404 are never retried.
The Anthropic SDK keeps its own built-in retries.

Each retry is reported through `on_retry`, so it shows up as a `retry` trace event.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.storage.supabase import StorageError
from app.tools.safe_fetch import FetchTimeout

T = TypeVar("T")

MAX_ATTEMPTS = 3
STORE_FETCH_ATTEMPTS = 2
BASE_DELAY_S = 0.5


class RetryableStatus(Exception):
    """A 5xx answer from a store: worth one more try."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


def server_error(status: int) -> bool:
    return 500 <= status <= 599


def retryable_status(status: int) -> bool:
    return status == 429 or server_error(status)


def is_retryable(exc: BaseException) -> bool:
    """The general policy: timeouts, 429 and 5xx."""
    if isinstance(exc, (RetryableStatus, FetchTimeout)):
        return True
    if isinstance(exc, StorageError):
        return exc.status is None or retryable_status(exc.status)  # None: failed in transit
    return False


def is_retryable_store_fetch(exc: BaseException) -> bool:
    """Store fetches: timeouts and 5xx only (_fetch_once raises RetryableStatus for 5xx only)."""
    return isinstance(exc, FetchTimeout) or (isinstance(exc, RetryableStatus) and server_error(exc.status))


def backoff_s(attempt: int, base_s: float) -> float:
    """Delay before attempt+1: base * 2^(attempt-1), with ±50% jitter."""
    return base_s * 2 ** (attempt - 1) * random.uniform(0.5, 1.5)


async def with_retries(
    call: Callable[[], Awaitable[T]],
    on_retry: Callable[[int, BaseException], None],
    attempts: int = MAX_ATTEMPTS,
    retryable: Callable[[BaseException], bool] = is_retryable,
) -> T:
    """Await `call()`, retrying errors `retryable` accepts; the last error is raised."""
    for attempt in range(1, attempts + 1):
        try:
            return await call()
        except Exception as exc:
            if attempt == attempts or not retryable(exc):
                raise
            on_retry(attempt, exc)
            await asyncio.sleep(backoff_s(attempt, BASE_DELAY_S))
    raise AssertionError("unreachable")
