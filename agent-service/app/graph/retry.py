"""Retries for the graph's network calls (tenacity), with exponential backoff and jitter.

Store fetches (the user's page): only timeouts and 5xx, at most 2 attempts in
total. A 429 is never retried: stores like isurve.ge keep blocking, so the
scan goes straight to the fallback path. This overrides plan section 3.7 for
store fetches (see CLAUDE.md).

Everything else (Supabase Storage uploads): timeouts, 429 and 5xx, at most 3
attempts, as plan section 3.7 says. 403 and 404 are never retried.
The Anthropic SDK keeps its own built-in retries.

Browser renders of the store page count as store fetches (RenderTimeout is a
FetchTimeout). Only timeouts, 429 and 5xx are ever retried; 403 and 404 never.

Each retry is reported through `on_retry`, so it shows up as a `retry` trace event.
"""

import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt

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

    def before_sleep(state: RetryCallState) -> None:
        assert state.outcome is not None
        error = state.outcome.exception()
        assert error is not None
        on_retry(state.attempt_number, error)

    def wait(state: RetryCallState) -> float:
        return backoff_s(state.attempt_number, BASE_DELAY_S)  # read at call time: tests set it to 0

    retrying = AsyncRetrying(
        stop=stop_after_attempt(attempts),
        retry=retry_if_exception(retryable),
        wait=wait,
        before_sleep=before_sleep,
        reraise=True,
    )
    async for attempt in retrying:
        with attempt:
            return await call()
    raise AssertionError("unreachable")
