"""Background jobs that build a scan's 3D model after publish.

POST /scans/{id}/confirm marks the scan `queued` before its `done` line, so the
result page knows to poll; the job itself runs in an asyncio task. At most
`max_jobs` run at once, a few more wait, and the rest fail straight away.

    queued -> generating -> ready     model_url is set; the page switches to it
                         -> failed    model_error says why; the Fit Box stays
    queued -> skipped                 no photo good enough (model_error says so)

Each product is generated once: before generating, a job looks for another
scan of the same canonical URL or product identifier with a ready model, and
scales that one's raw (unscaled) model to its own confirmed size. Only the
scan that generated a model keeps its raw file, so the earlier scans are tried
newest first until one has it; if none does, a new model is generated. The
lookup runs once a job has its slot, so two queued scans of one product share it.

Progress goes to the scan's trace as `model3d` events. Jobs left queued or
generating by a stopped backend are failed at startup (fail_stale_models).
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.budget.daily import DailyBudget
from app.db.queries import ScanUpdate
from app.db.store import ScanStore
from app.geometry.optimize_model import export_glb
from app.geometry.scale_model import ModelRejected, load_model, scale_to_dims
from app.graph.state import Dims
from app.llm.client import CallUsage, LLM
from app.model3d.photos import PICK_COST_USD, Chosen, FetchBytes, download_photos, pick_photo
from app.model3d.providers.base import ModelProvider, ProviderError
from app.model3d.storage import ModelFiles, model_path, raw_model_path
from app.observability.trace import ScanTrace, TraceSink, call_metrics, make_trace
from app.storage.supabase import StorageError
from app.tools.safe_fetch import make_client, safe_fetch_bytes

log = logging.getLogger(__name__)

NODE = "model3d"
MAX_WAITING = 4  # jobs queued behind the running ones; more than that fail at once
# Supabase Storage answers a missing public file with 400 (checked 2026-12-02), some versions with 404.
MISSING_FILE_STATUSES = (400, 404)

NO_PHOTO = "no product photo large enough for a 3D model"
QUEUE_FULL = "too many 3D models in progress, try again later"
STORAGE_FAILED = "the 3D model couldn't be saved"
UNEXPECTED = "3D model failed"
STALE_REASON = "the server restarted before the 3D model was ready"
STALE_SUMMARY = "3D model stopped: the backend restarted while it was being built"

_PICK_LABELS = {"primary": "the main photo", "largest": "the largest photo", "luna": "Luna's pick"}


class ModelFailure(Exception):
    """A job ends as failed (or skipped) with this one-line reason."""

    def __init__(self, reason: str, status: str = "failed") -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class ModelJob:
    """What a job needs from the finished scan (read from its checkpoint)."""

    scan_id: str
    canonical_url: str
    identifiers: list[str]
    dims: Dims
    page: dict[str, Any]  # images and primary_image


@dataclass
class ModelJobs:
    store: ScanStore
    files: ModelFiles
    provider: ModelProvider
    sink: TraceSink
    load_job: Callable[[str], Awaitable[ModelJob | None]]
    llm: LLM | None = None
    budget: DailyBudget | None = None
    max_scan_usd: float = 0.10
    max_jobs: int = 1
    max_waiting: int = MAX_WAITING
    fetch: FetchBytes = safe_fetch_bytes
    photo_client: Callable[[], httpx.AsyncClient] = make_client  # SSRF-guarded, for store photos
    _slots: asyncio.Semaphore = field(init=False)
    _tasks: set[asyncio.Task[None]] = field(init=False, default_factory=set)

    def __post_init__(self) -> None:
        self._slots = asyncio.Semaphore(self.max_jobs)

    # --- starting and stopping -------------------------------------------------------------

    async def enqueue(self, scan_id: str, first_seq: int) -> None:
        """Mark the scan queued (or failed, when too many are waiting) and start its job.

        Awaited before the confirm stream's `done` line, so the result page's first
        GET already sees `queued`. Never raises: the Fit Box is done either way.
        """
        try:
            if len(self._tasks) >= self.max_jobs + self.max_waiting:
                await self.store.update_model(scan_id, {"model_status": "failed", "model_error": QUEUE_FULL})
                return
            await self.store.update_model(scan_id, {"model_status": "queued", "model_error": None})
        except Exception:
            log.exception("Could not queue the 3D model for scan %s", scan_id)
            return
        trace = ScanTrace(scan_id, first_seq=first_seq, sink=self.sink)
        task = asyncio.create_task(self._run(scan_id, trace), name=f"model3d-{scan_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        """Cancel running jobs; the next startup marks them failed (fail_stale_models)."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def wait_idle(self) -> None:
        """Tests and scripts: wait for every job to finish."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # --- one job ---------------------------------------------------------------------------

    def _record(self, trace: ScanTrace, kind: str, summary: str, **metrics: Any) -> None:
        trace.record(make_trace(NODE, kind, summary, **metrics))  # type: ignore[arg-type]

    async def _run(self, scan_id: str, trace: ScanTrace) -> None:
        if self._slots.locked():
            self._record(trace, "decision", "Waiting for another 3D model to finish")
        started = time.perf_counter()
        try:
            async with self._slots:
                self._record(trace, "node_start", "Building the 3D model from the store's photos")
                job = await self.load_job(scan_id)
                if job is None:
                    raise ModelFailure(UNEXPECTED)
                await self._build(job, trace)
        except asyncio.CancelledError:
            raise
        except ModelFailure as failure:
            await self._finish_failed(scan_id, trace, failure.reason, failure.status, started)
        except ModelRejected as rejected:  # empty, untextured, wrong proportions, too large
            await self._finish_failed(scan_id, trace, str(rejected), "failed", started)
        except Exception:
            log.exception("3D model job for scan %s crashed", scan_id)
            await self._finish_failed(scan_id, trace, UNEXPECTED, "failed", started)

    async def _finish_failed(self, scan_id: str, trace: ScanTrace, reason: str, status: str, started: float) -> None:
        kind = "decision" if status == "skipped" else "error"
        summary = f"No 3D model: {reason}" if status == "skipped" else f"3D model failed: {reason}"
        self._record(trace, kind, summary, duration_ms=_ms_since(started))
        try:
            await self.store.update_model(scan_id, {"model_status": status, "model_error": reason})  # type: ignore[typeddict-item]
        except Exception:
            log.exception("Could not save the 3D model status for scan %s", scan_id)

    async def _build(self, job: ModelJob, trace: ScanTrace) -> None:
        started = time.perf_counter()
        reused = await self._reuse(job, trace)
        raw, source_image = reused if reused is not None else await self._generate(job, trace)
        scene, stretch = await asyncio.to_thread(lambda: scale_to_dims(load_model(raw), job.dims))
        if stretch.warn:
            self._record(trace, "warning", f"The model was stretched up to {stretch.max:.0%} to fit the confirmed size")
        data = await asyncio.to_thread(export_glb, scene)
        url = await self._upload(model_path(job.scan_id), data, trace)
        await self._set(job.scan_id, {
            "model_status": "ready", "model_url": url, "model_error": None,
            "model_source_image": source_image, "model_stretch": stretch.as_dict(),
        })
        self._record(
            trace, "node_end", f"3D model ready ({len(data) / 1_048_576:.1f} MB), scaled to the confirmed size",
            duration_ms=_ms_since(started),
        )

    async def _reuse(self, job: ModelJob, trace: ScanTrace) -> tuple[bytes, str | None] | None:
        """The raw model of an earlier scan of this product, or None to generate one.

        Only a scan that generated its model keeps the raw file; one that reused a
        model doesn't, so the candidates are tried newest first until one has it.
        """
        candidates = await self.store.ready_models_for(job.scan_id, job.canonical_url, job.identifiers)
        for candidate in candidates:
            raw = await self._download_if_present(raw_model_path(candidate["scan_id"]), trace)
            if raw is None:
                continue
            await self._set(job.scan_id, {"model_status": "generating"})
            self._record(
                trace, "decision", f"Reusing the 3D model already made for this product (scan {candidate['scan_id']})"
            )
            return raw, candidate.get("model_source_image")
        if candidates:
            self._record(trace, "decision", "No saved 3D model of this product to reuse; generating a new one")
        return None

    async def _generate(self, job: ModelJob, trace: ScanTrace) -> tuple[bytes, str]:
        """Choose a photo, generate, optimise and keep the raw model. Returns (raw GLB, photo URL)."""
        async with self.photo_client() as client:
            photos = await download_photos(job.page, client, self.fetch)
        if not photos:
            raise ModelFailure(NO_PHOTO, status="skipped")
        await self._set(job.scan_id, {"model_status": "generating"})
        chosen = await pick_photo(photos, self.llm, await self._pick_allowed(job.scan_id))
        await self._count_usage(job.scan_id, chosen.usage)
        self._record(trace, "decision", _pick_summary(chosen, len(photos)), **call_metrics(chosen.usage))
        self._record(trace, "tool_call", f"Generating the 3D model on Hugging Face ({self.provider.name})")
        started = time.perf_counter()
        try:
            glb = await self.provider.generate(chosen.data)
        except ProviderError as exc:
            raise ModelFailure(exc.reason) from None
        self._record(
            trace, "tool_result", f"Model generated ({len(glb) / 1_048_576:.1f} MB)", duration_ms=_ms_since(started)
        )
        raw = await asyncio.to_thread(_optimised, glb)
        await self._upload(raw_model_path(job.scan_id), raw, trace)
        return raw, chosen.url

    # --- helpers ---------------------------------------------------------------------------

    async def _pick_allowed(self, scan_id: str) -> bool:
        """The photo pick may use Luna if the daily budget and the scan's cap leave room."""
        if self.llm is None:
            return False
        row = await self.store.get(scan_id) or {}
        spent = float(row.get("cost_usd_estimate") or 0)
        if spent + PICK_COST_USD > self.max_scan_usd:
            return False
        return self.budget is None or await self.budget.allows()

    async def _count_usage(self, scan_id: str, usage: CallUsage | None) -> None:
        if usage is None:
            return
        try:
            await self.store.add_scan_usage(scan_id, usage)
        except Exception:
            log.exception("Could not add the photo pick's usage to scan %s", scan_id)

    async def _set(self, scan_id: str, fields: ScanUpdate) -> None:
        await self.store.update_model(scan_id, fields)

    def _retry_reporter(self, trace: ScanTrace) -> Callable[[int, BaseException], None]:
        def report(attempt: int, exc: BaseException) -> None:
            self._record(trace, "retry", f"Storage attempt {attempt} failed ({type(exc).__name__}); retrying")

        return report

    async def _upload(self, path: str, data: bytes, trace: ScanTrace) -> str:
        try:
            return await self.files.upload(path, data, self._retry_reporter(trace))
        except StorageError as exc:
            log.warning("3D model upload failed: %s", exc)
            raise ModelFailure(STORAGE_FAILED) from None

    async def _download_if_present(self, path: str, trace: ScanTrace) -> bytes | None:
        """The file's bytes, or None when Storage has no such file (other failures still fail the job)."""
        try:
            return await self.files.download(path, self._retry_reporter(trace))
        except StorageError as exc:
            if exc.status in MISSING_FILE_STATUSES:
                return None
            log.warning("3D model download failed: %s", exc)
            raise ModelFailure(STORAGE_FAILED) from None


def _optimised(glb: bytes) -> bytes:
    """The generated model checked and made phone-friendly, still at its own size."""
    return export_glb(load_model(glb))


def _pick_summary(chosen: Chosen, count: int) -> str:
    label = _PICK_LABELS.get(chosen.method, chosen.method)
    return f"Photo for the 3D model ({label}, from {count}): {chosen.reason}"


def _ms_since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


async def fail_stale_models(store: ScanStore) -> list[str]:
    """At startup: jobs live inside the process, so any still queued or generating are dead.
    Logged, never raised: this must not stop the backend starting."""
    try:
        failed = await store.fail_stale_models(STALE_REASON, STALE_SUMMARY)
    except Exception:
        log.exception("Could not clean up stale 3D model jobs")
        return []
    if failed:
        log.warning("Marked %d stale 3D model jobs as failed: %s", len(failed), ", ".join(failed))
    return failed


def job_from_state(scan_id: str, state: dict[str, Any], identifiers: Sequence[str]) -> ModelJob | None:
    """A ModelJob from the finished scan's checkpoint values; None without confirmed dims."""
    confirmed = state.get("confirmed")
    if not confirmed:
        return None
    page = state.get("page") or {}
    return ModelJob(
        scan_id=scan_id,
        canonical_url=state.get("canonical_url") or "",
        identifiers=list(identifiers),
        dims=confirmed,
        page={"images": page.get("images") or [], "primary_image": page.get("primary_image")},
    )
