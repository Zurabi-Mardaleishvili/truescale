import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.api.runs import ScanService, fail_stale_scans
from app.api.scans import router as scans_router
from app.budget.daily import DailyBudget
from app.config import load_settings
from app.db.pool import Pool, create_pool, get_pool, open_pool
from app.db.store import PgScanStore
from app.demo.replay import ReplayLibrary
from app.graph.build import compile_graph, create_checkpointer
from app.graph.context import live_context
from app.llm.claude import Claude, make_client
from app.model3d.jobs import ModelJobs, fail_stale_models
from app.model3d.providers.hf_space import HFSpaceProvider
from app.model3d.storage import SupabaseModelFiles
from app.observability.langsmith import env_secrets, setup_tracing
from app.observability.trace import TraceSink
from app.rag.norms import catalog_from_rows
from app.safety.access_code import require_access_code
from app.safety.ratelimit import limiter
from app.tools.browser import shutdown_browser

log = logging.getLogger(__name__)

# Fails here, at startup, if a required variable is missing (names only, no values).
settings = load_settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if settings.demo_replay_only:
        # Offline fallback: no database, Claude or storage; app/api/scans.py answers
        # demo URLs from demo/recordings/ and every other scan with a 503.
        log.warning("DEMO_REPLAY_ONLY is on: serving recorded demo scans only")
        app.state.scans = None
        yield
        return
    pool = create_pool(settings.database_url)
    await open_pool(pool)
    http = httpx.AsyncClient()
    store = PgScanStore(pool)
    await fail_stale_scans(store)
    await fail_stale_models(store)
    sink = TraceSink(store.save_trace_events)
    sink.start()
    budget = DailyBudget(settings.daily_budget_usd, store.add_daily_usage)
    budget.start()
    tracer = setup_tracing(settings.langsmith_tracing, env_secrets(os.environ))
    anthropic = make_client(settings.anthropic_api_key, tracer)
    claude = Claude(anthropic, on_usage=[budget.record])  # every Claude call counts against the daily budget
    checkpointer = await create_checkpointer(pool)
    norms = catalog_from_rows(await store.category_norms())  # once; the classifier's prompt is built from it
    scans = ScanService(
        graph=compile_graph(checkpointer),
        context=live_context(http, settings, store.save_published, claude, norms, store.confirmation_by_identifier),
        store=store,
        sink=sink,
        budget=budget,
    )
    if settings.enable_auto_3d:
        scans.models = ModelJobs(
            store=store,
            files=SupabaseModelFiles(http, settings),
            provider=HFSpaceProvider(settings.model3d_space, settings.hf_token, settings.model3d_timeout_s),
            sink=sink,
            load_job=scans.model_job,
            claude=claude,
            budget=budget,
            max_scan_usd=settings.max_scan_usd,
            max_jobs=settings.model3d_max_jobs,
        )
    app.state.pool, app.state.http, app.state.scans = pool, http, scans
    try:
        yield
    finally:
        await scans.runs.shutdown()
        if scans.models is not None:
            await scans.models.shutdown()
        await sink.close()
        await budget.close()
        await anthropic.close()
        if tracer is not None:
            await asyncio.to_thread(tracer.flush, 5.0)  # upload the last traces before exit
        await http.aclose()
        await pool.close()
        await shutdown_browser()  # closes Chromium on its own loop, then stops that loop


app = FastAPI(lifespan=lifespan)
app.state.settings = settings
app.state.replays = ReplayLibrary(only=settings.demo_replay_only)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(scans_router)


@app.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/health/db", dependencies=[Depends(require_access_code)])
async def health_db(pool: Annotated[Pool, Depends(get_pool)]) -> dict[str, bool]:
    async with pool.connection() as conn:
        cur = await conn.execute("select 1 as one")
        row = await cur.fetchone()
    return {"db": row is not None and row["one"] == 1}
