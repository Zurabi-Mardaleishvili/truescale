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
from app.config import load_settings
from app.db.pool import Pool, create_pool, get_pool, open_pool
from app.db.store import PgScanStore
from app.graph.build import compile_graph, create_checkpointer
from app.graph.context import live_context
from app.observability.trace import TraceSink
from app.safety.access_code import require_access_code
from app.safety.ratelimit import limiter
from app.tools.browser import browser_loop

# Fails here, at startup, if a required variable is missing (names only, no values).
settings = load_settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = create_pool(settings.database_url)
    await open_pool(pool)
    http = httpx.AsyncClient()
    store = PgScanStore(pool)
    await fail_stale_scans(store)
    sink = TraceSink(store.save_trace_events)
    sink.start()
    checkpointer = await create_checkpointer(pool)
    scans = ScanService(
        graph=compile_graph(checkpointer),
        context=live_context(http, settings, store.save_published),
        store=store,
        sink=sink,
    )
    app.state.pool, app.state.http, app.state.scans = pool, http, scans
    try:
        yield
    finally:
        await scans.runs.shutdown()
        await sink.close()
        await http.aclose()
        await pool.close()
        browser_loop.stop()


app = FastAPI(lifespan=lifespan)
app.state.settings = settings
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
