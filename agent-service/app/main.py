import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import httpx
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.config import load_settings
from app.db.pool import Pool, create_pool, get_pool, open_pool
from app.geometry.fitbox import MAX_DIMENSION_MM, build_box_glb, build_cylinder_glb
from app.safety.access_code import access_code_matches
from app.storage.supabase import StorageError, upload_bytes
from app.tools.browser import browser_loop

# Fails here, at startup, if a required variable is missing (names only, no values).
settings = load_settings()

FITBOX_BUCKET = "fitboxes"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = create_pool(settings.database_url)
    await open_pool(pool)
    app.state.pool = pool
    app.state.http = httpx.AsyncClient()
    try:
        yield
    finally:
        await app.state.http.aclose()
        await pool.close()
        browser_loop.stop()


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_http(request: Request) -> httpx.AsyncClient:
    return request.app.state.http


def require_access_code(x_access_code: Annotated[str, Header()] = "") -> None:
    if not access_code_matches(x_access_code, settings.demo_access_code):
        raise HTTPException(status_code=403)


@app.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/health/db", dependencies=[Depends(require_access_code)])
async def health_db(pool: Annotated[Pool, Depends(get_pool)]) -> dict[str, bool]:
    async with pool.connection() as conn:
        cur = await conn.execute("select 1 as one")
        row = await cur.fetchone()
    return {"db": row is not None and row["one"] == 1}


# --- TEMPORARY: manual Fit Box test (plan section 11). Remove when publish exists. ---

Millimetres = Annotated[float, Field(gt=0, le=MAX_DIMENSION_MM)]


class BoxRequest(BaseModel):
    shape: Literal["box"]
    length_mm: Millimetres
    width_mm: Millimetres
    height_mm: Millimetres


class CylinderRequest(BaseModel):
    shape: Literal["cylinder"]
    diameter_mm: Millimetres
    height_mm: Millimetres


def build_fitbox_glb(req: BoxRequest | CylinderRequest) -> bytes:
    if isinstance(req, BoxRequest):
        return build_box_glb(req.length_mm, req.width_mm, req.height_mm)
    return build_cylinder_glb(req.diameter_mm, req.height_mm)


@app.post("/fitbox", dependencies=[Depends(require_access_code)])
async def fitbox(
    req: Annotated[BoxRequest | CylinderRequest, Body(discriminator="shape")],
    http: Annotated[httpx.AsyncClient, Depends(get_http)],
) -> dict[str, str | int]:
    data = await asyncio.to_thread(build_fitbox_glb, req)
    path = f"test/{uuid.uuid4()}.glb"
    try:
        url = await upload_bytes(
            http, settings.supabase_url, settings.supabase_secret_key, FITBOX_BUCKET, path, data
        )
    except StorageError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return {"url": url, "path": f"{FITBOX_BUCKET}/{path}", "bytes": len(data)}
