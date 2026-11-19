import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.config import load_settings
from app.db.pool import Pool, create_pool, get_pool, open_pool
from app.tools.browser import browser_loop

# Fails here, at startup, if a required variable is missing (names only, no values).
settings = load_settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = create_pool(settings.database_url)
    await open_pool(pool)
    app.state.pool = pool
    try:
        yield
    finally:
        await pool.close()
        browser_loop.stop()


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/health/db")
async def health_db(
    pool: Annotated[Pool, Depends(get_pool)],
    x_access_code: Annotated[str, Header()] = "",
) -> dict[str, bool]:
    if not secrets.compare_digest(x_access_code.encode(), settings.demo_access_code.encode()):
        raise HTTPException(status_code=403)
    async with pool.connection() as conn:
        cur = await conn.execute("select 1 as one")
        row = await cur.fetchone()
    return {"db": row is not None and row["one"] == 1}
