"""The daily spend cap (plan section 3.8), kept in the daily_usage table.

At the start of each scan, one upsert counts the scan and returns the day's
estimated cost so far, so the check sees spending from every process (the
backend, scripts) in one round trip. If that estimate (plus this process's
costs not yet saved) has reached DAILY_BUDGET_USD, the scan takes only the
deterministic path. DAILY_BUDGET_USD=0 turns the AI steps off.

Each Claude call's usage is added in memory at once and written from one
background task, coalesced per day, so a scan never waits on the database
in Singapore. Days are UTC dates, like Anthropic's billing.

If the check can't reach the database, the scan goes without AI (fail closed).
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal, TypedDict

from app.llm.claude import CallUsage

log = logging.getLogger(__name__)


class DailyDelta(TypedDict):
    scans: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


# (day, amounts to add) → the day's estimated cost after adding them
AddDailyUsage = Callable[[date, DailyDelta], Awaitable[float]]


def utc_today() -> date:
    return datetime.now(UTC).date()


def zero_delta() -> DailyDelta:
    return {"scans": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}


BudgetState = Literal["ok", "spent", "unavailable"]

BUDGET_SUMMARIES: dict[BudgetState, str] = {
    "ok": "",
    "spent": "Today's AI budget is used up: this scan reads only the store's own data, no AI steps",
    "unavailable": "Couldn't check today's AI budget: this scan reads only the store's own data, no AI steps",
}


@dataclass(frozen=True)
class BudgetCheck:
    state: BudgetState

    @property
    def allowed(self) -> bool:
        return self.state == "ok"

    @property
    def summary(self) -> str:
        return BUDGET_SUMMARIES[self.state]


class DailyBudget:
    def __init__(self, limit_usd: float, add: AddDailyUsage, today: Callable[[], date] = utc_today) -> None:
        self.limit_usd = limit_usd
        self._add = add
        self._today = today
        self._queued: dict[date, DailyDelta] = {}  # recorded, not yet handed to the writer
        self._unsaved_cost: dict[date, float] = {}  # recorded, not yet confirmed written
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._task: asyncio.Task[None] | None = None

    # --- the check, once per scan ---------------------------------------------------------------

    async def open_scan(self) -> BudgetCheck:
        """Count a new scan and say whether it may use Claude."""
        day = self._today()
        delta = zero_delta()
        delta["scans"] = 1
        try:
            saved = await self._add(day, delta)
        except Exception:
            log.exception("Could not read today's AI spend; this scan goes without AI")
            return BudgetCheck("unavailable")
        spent = saved + self._unsaved_cost.get(day, 0.0)
        return BudgetCheck("ok" if spent < self.limit_usd else "spent")

    async def allows(self) -> bool:
        """Whether today's spend leaves room for Claude, without counting a scan
        (for work after a scan, like the 3D model's photo pick). False if unknown."""
        day = self._today()
        try:
            saved = await self._add(day, zero_delta())
        except Exception:
            log.exception("Could not read today's AI spend; skipping the optional Claude call")
            return False
        return saved + self._unsaved_cost.get(day, 0.0) < self.limit_usd

    # --- recording every call -------------------------------------------------------------------

    def record(self, usage: CallUsage) -> None:
        """A Claude call's usage: counted in memory now, written in the background. Never blocks."""
        day = self._today()
        delta = self._queued.setdefault(day, zero_delta())
        delta["input_tokens"] += usage.prompt_tokens
        delta["output_tokens"] += usage.output_tokens
        delta["cost_usd"] += usage.cost_usd
        self._unsaved_cost[day] = self._unsaved_cost.get(day, 0.0) + usage.cost_usd
        self._idle.clear()
        self._wake.set()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="daily-usage")

    async def flush(self, timeout_s: float = 5.0) -> bool:
        """Wait until everything recorded so far is written (or dropped). False on timeout."""
        if self._task is None:
            return not self._queued
        try:
            async with asyncio.timeout(timeout_s):
                await self._idle.wait()
        except TimeoutError:
            return False
        return True

    async def close(self, timeout_s: float = 5.0) -> None:
        if self._task is None:
            return
        if not await self.flush(timeout_s):
            log.warning("Dropping unsaved daily usage at shutdown: %s", self._queued)
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            batch, self._queued = self._queued, {}
            for day, delta in batch.items():
                await self._write(day, delta)
            if not self._queued:
                self._idle.set()

    async def _write(self, day: date, delta: DailyDelta) -> None:
        try:
            await self._add(day, delta)
        except Exception:
            # Kept in _unsaved_cost: this process still counts it against the budget.
            log.exception("Could not save daily usage for %s: %s", day, delta)
            return
        self._unsaved_cost[day] = max(0.0, self._unsaved_cost.get(day, 0.0) - delta["cost_usd"])
