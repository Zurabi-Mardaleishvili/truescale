"""The scan API (plan section 5).

    POST /scans                 {url, rescan?} → NDJSON until awaiting_confirmation
    POST /scans/{id}/confirm    {shape, dims}  → NDJSON until done
    GET  /scans/{id}                           → status, dims, evidence, trace (reloads, result page)

The two POSTs need the access code; GET doesn't, because the result page
is opened on phones through the QR code. See app/api/runs.py for the line format.
A scan reuses a confirmed result for the same page or model number unless
`rescan` is true (app/rag/confirmations.py).

Replay mode (app/demo/replay.py): with `x-demo-replay: 1`, or always when the
backend runs with DEMO_REPLAY_ONLY, POST /scans for a demo URL streams its
recording instead of running the graph. Its scan id is "demo-<slug>", and
the confirm and GET of that id are answered from the same recording.
"""

from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.runs import ScanService
from app.demo.replay import ReplayLibrary, stream_part
from app.geometry.fitbox import MAX_DIMENSION_MM
from app.graph.state import Dims
from app.safety.access_code import AccessCodeHeader, check_access_code
from app.safety.ratelimit import CONFIRM_LIMIT, READ_LIMIT, SCAN_LIMIT, limiter
from app.safety.ssrf import BlockedURL, check_url
from app.tools.urls import canonical_url, domain_of

router = APIRouter(prefix="/scans", tags=["scans"])

NDJSON = "application/x-ndjson"
STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
FLUSH_TIMEOUT_S = 3.0
MAX_URL_LENGTH = 2048
OFFLINE_DETAIL = "This server only replays the recorded demo links right now."

ScanId = Annotated[str, Path(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")]
Millimetres = Annotated[float, Field(gt=0, le=MAX_DIMENSION_MM, allow_inf_nan=False)]


class ScanRequest(BaseModel):
    url: str = Field(min_length=1, max_length=MAX_URL_LENGTH)
    rescan: bool = False  # measure again, ignoring confirmed results for this page or model


class BoxDims(BaseModel):
    model_config = ConfigDict(extra="forbid")
    length_mm: Millimetres
    width_mm: Millimetres
    height_mm: Millimetres


class CylinderDims(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diameter_mm: Millimetres
    height_mm: Millimetres


class ConfirmRequest(BaseModel):
    shape: Literal["box", "cylinder"]
    dims: BoxDims | CylinderDims

    @model_validator(mode="after")
    def dims_match_shape(self) -> "ConfirmRequest":
        expected = BoxDims if self.shape == "box" else CylinderDims
        if not isinstance(self.dims, expected):
            raise ValueError(f"dims don't match shape {self.shape!r}")
        return self

    def confirmed(self) -> Dims:
        return {"shape": self.shape, **self.dims.model_dump()}  # type: ignore[typeddict-item]


def get_scans(request: Request) -> ScanService | None:
    """The live scan service; None when the backend runs with DEMO_REPLAY_ONLY."""
    return request.app.state.scans


def get_replays(request: Request) -> ReplayLibrary:
    return request.app.state.replays


Scans = Annotated[ScanService | None, Depends(get_scans)]
Replays = Annotated[ReplayLibrary, Depends(get_replays)]
DemoReplayHeader = Annotated[str, Header(alias="x-demo-replay")]


def live(scans: ScanService | None) -> ScanService:
    """The scan service, or 503 in replay-only mode (no database, no Claude)."""
    if scans is None:
        raise HTTPException(status_code=503, detail=OFFLINE_DETAIL)
    return scans


def checked_url(raw: str) -> str:
    """The pasted URL, stripped; 400 unless it's a plain http(s) URL with a host."""
    url = raw.strip()
    try:
        check_url(httpx.URL(url))
    except (httpx.InvalidURL, BlockedURL):
        raise HTTPException(status_code=400, detail="Paste a full product link starting with https://.") from None
    return url


def ndjson(body: Any) -> StreamingResponse:
    return StreamingResponse(body, media_type=NDJSON, headers=STREAM_HEADERS)


# The access code is checked in the body, after slowapi has counted the
# request, so guessing codes uses up the rate limit too.


@router.post("")
@limiter.limit(SCAN_LIMIT)
async def start_scan(
    request: Request,
    body: ScanRequest,
    scans: Scans,
    replays: Replays,
    x_access_code: AccessCodeHeader = "",
    x_demo_replay: DemoReplayHeader = "",
) -> StreamingResponse:
    check_access_code(request, x_access_code)
    url = checked_url(body.url)
    canonical = canonical_url(url)
    if replays.is_on(x_demo_replay) and (recording := await replays.by_url(canonical)) is not None:
        return ndjson(stream_part(recording, "start"))
    scans = live(scans)
    scan_id = await scans.store.create(url, canonical, domain_of(url))
    return ndjson(scans.start(scan_id, url, canonical, rescan=body.rescan))


@router.post("/{scan_id}/confirm")
@limiter.limit(CONFIRM_LIMIT)
async def confirm_scan(
    request: Request,
    scan_id: ScanId,
    body: ConfirmRequest,
    scans: Scans,
    replays: Replays,
    x_access_code: AccessCodeHeader = "",
) -> StreamingResponse:
    check_access_code(request, x_access_code)
    if (recording := await replays.by_scan_id(scan_id)) is not None:
        return ndjson(stream_part(recording, "confirm"))  # the recorded build, whatever was typed
    scans = live(scans)
    # Events of the first run may still be on their way to the database; the
    # claim reads their highest seq, so the resumed run continues after it.
    await scans.sink.flush(FLUSH_TIMEOUT_S)
    last_seq = await scans.store.claim_for_confirmation(scan_id)
    if last_seq is None:
        if await scans.store.get(scan_id) is None:
            raise HTTPException(status_code=404, detail="No scan with this id.")
        raise HTTPException(status_code=409, detail="This scan isn't waiting for confirmation.")
    return ndjson(scans.confirm(scan_id, body.confirmed(), last_seq + 1))


@router.get("/{scan_id}")
@limiter.limit(READ_LIMIT)
async def read_scan(request: Request, scan_id: ScanId, scans: Scans, replays: Replays) -> dict[str, Any]:
    if (recording := await replays.by_scan_id(scan_id)) is not None:
        return recording.view()
    view = await live(scans).view(scan_id)
    if view is None:
        raise HTTPException(status_code=404, detail="No scan with this id.")
    return view
