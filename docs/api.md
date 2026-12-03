# Backend API

The FastAPI backend in `agent-service/`. In production the base URL is `https://56-228-100-236.sslip.io` (Caddy on AWS, [deployment.md](deployment.md)). Locally it is `http://127.0.0.1:8765`. In the ngrok fallback it is `https://quotation-labrador-scolding.ngrok-free.dev`. The frontend calls it only through `frontend/lib/api.ts`.

| Method | Path | Rate limit (per client) | Returns |
|---|---|---|---|
| GET | `/health` | none | `{"ok": true}` |
| GET | `/health/db` | none | `{"db": true}` |
| POST | `/scans` | 10/minute and 60/hour | NDJSON stream until `awaiting_confirmation` |
| POST | `/scans/{scan_id}/confirm` | 20/minute | NDJSON stream until `done` |
| GET | `/scans/{scan_id}` | 60/minute | JSON view of the scan |

## Headers

| Header | Direction | Meaning |
|---|---|---|
| `x-demo-replay` | request | `1`, `true`, `on` or `yes` turns on replay mode for this request ([demo.md](demo.md)). |
| `ngrok-skip-browser-warning` | request | Any value. Only matters in the ngrok fallback: without it, ngrok's free plan may answer a browser with its HTML warning page instead of the backend's JSON. `lib/api.ts` always sends `true`, so switching to the fallback needs no code change. Caddy passes it through and the backend ignores it. |
| `Content-Type: application/json` | request | For the two POST bodies. |
| `X-Forwarded-For` | request (set by Caddy; by ngrok in the fallback) | The rate-limit key is its **last** address. Caddy trusts no proxies, so it ignores any value the client sent and sets the client's address; ngrok appends it after the client's own entries. Either way a spoofed header can't dodge the limit. Without it (local development), the key is the socket address. |
| `Content-Type: application/x-ndjson` | response | The two POST streams. Also `Cache-Control: no-cache` and `X-Accel-Buffering: no`, so nothing buffers the stream. |

CORS allows the origins in `ALLOWED_ORIGINS`, with all methods and headers.

## GET /health

No database access. Use it to check that the process and the proxy in front of it are up. In PowerShell:

```powershell
curl.exe -m 10 https://56-228-100-236.sslip.io/health      # production (AWS)
curl.exe -m 5 http://127.0.0.1:8765/health                 # local backend
curl.exe -m 10 -H "ngrok-skip-browser-warning: true" https://quotation-labrador-scolding.ngrok-free.dev/health   # ngrok fallback
```

Each prints `{"ok":true}`.

## GET /health/db

Runs `select 1` on the database pool and returns `{"db": true}`:

```powershell
curl.exe -m 10 https://56-228-100-236.sslip.io/health/db   # production (AWS)
curl.exe -m 10 http://127.0.0.1:8765/health/db             # local backend
```

Don't use it in `DEMO_REPLAY_ONLY` mode: there is no database pool, so the call fails with a server error.

## POST /scans

Starts a scan and streams it up to the confirmation pause.

Request body:

```json
{"url": "https://jysk.ge/product/dining-table-gribskov-%C3%B8120-oak-3640295/", "rescan": false}
```

| Field | Type | Rules |
|---|---|---|
| `url` | string | 1 to 2048 characters; must be a plain `http` or `https` URL with a host and no username or password |
| `rescan` | boolean, default `false` | `true` ignores confirmed results for this page or model and measures again |

What happens:

1. In replay mode, a URL whose canonical form matches a recording streams that recording ([demo.md](demo.md)).
2. Otherwise a `scans` row is created with an 8-character id, and the graph runs in a background task. If the browser disconnects, the run still finishes and saves its result.

Errors before the stream starts:

| Status | When | Body |
|---|---|---|
| 400 | The URL isn't a plain http(s) URL with a host | `{"detail": "Paste a full product link starting with https://."}` |
| 422 | Body doesn't match the schema (e.g. no `url`, or longer than 2048) | FastAPI's validation error |
| 429 | Rate limit exceeded | `{"error": "Rate limit exceeded: 10 per 1 minute"}` (slowapi) |
| 503 | `DEMO_REPLAY_ONLY` is on and the URL has no recording | `{"detail": "This server only replays the recorded demo links right now."}` |

Once the stream has started, the status is 200. A failure during the run arrives as an `error` line.

## POST /scans/{scan_id}/confirm

Resumes a scan that is waiting for confirmation with the user's dimensions, then builds and publishes the Fit Box.

`scan_id`: 1 to 32 characters of `A-Z a-z 0-9 _ -` (otherwise 422).

Request body, in millimetres:

```json
{"shape": "box", "dims": {"length_mm": 760, "width_mm": 450, "height_mm": 1080}}
```

```json
{"shape": "cylinder", "dims": {"diameter_mm": 1200, "height_mm": 750}}
```

Each side must be a finite number above 0 and at most 50,000. `dims` must match `shape` exactly; extra fields are rejected (422).

| Status | When |
|---|---|
| 404 | `{"detail": "No scan with this id."}` |
| 409 | `{"detail": "This scan isn't waiting for confirmation."}`: it is still running, already confirmed or failed. The claim is atomic, so two confirms can't both resume one scan. |
| 422 | Invalid body or scan id |
| 429 | Rate limit exceeded |
| 503 | `DEMO_REPLAY_ONLY` and the id isn't a recording |

For a replayed scan (`demo-<slug>`), the recorded build is streamed whatever dimensions were sent.

## GET /scans/{scan_id}

The scan's current state, for reloads, the confirm form after a reload, and the result page. Anyone with the scan id can read it, because the result page is opened on phones through a QR code. The answer therefore leaves out the pasted URL (it can carry tokens), the product identity, token counts and costs.

| Field | Meaning |
|---|---|
| `scan_id`, `status` | `running`, `awaiting_confirmation`, `done` or `failed` |
| `name`, `domain` | Product name from the page; the store's host without `www.` |
| `dims` | The confirmed size when `done`, otherwise the proposed one (may be partial or `null`) |
| `confirmed` | `true` when `done` |
| `missing` | Fields still needed (empty when done) |
| `confidence`, `confidence_level` | The computed score and `high`/`medium`/`low` |
| `fitbox_url` | Public URL of the Fit Box GLB, once published |
| `model_url`, `model_status`, `model_error` | The automatic 3D model ([3d-models.md](3d-models.md)); `model_status` is `null` when the feature was off |
| `evidence` | Every candidate, as in the confirm form |
| `size_options` | Sizes for different variants (empty when done) |
| `recalled` | `{"confirmed_at", "match"}` when the size is a reused confirmed result (null when done) |
| `images` | Product photo URLs |
| `trace` | Saved trace events: `seq`, `ts`, `node`, `kind`, `summary`, `duration_ms` (no tokens or costs) |
| `demo_slug` | Only on a replayed scan |

`404 {"detail": "No scan with this id."}` when there is no such scan. 503 in `DEMO_REPLAY_ONLY` mode for an id that isn't a recording. 429 over 60 requests a minute; the frontend polls every 2 s and backs off 15 s after a 429.

## The streamed lines

Both POSTs answer with NDJSON: one JSON object per line, each with a `type`. The examples below are real lines from `demo/recordings/`, shortened where marked.

| Type | When | Fields |
|---|---|---|
| `scan` | First line of both streams | `scan_id`, `status: "running"` |
| `trace` | Every step | `scan_id`, `seq`, `ts`, `node`, `kind`, `summary`, optional `duration_ms`, `input_tokens`, `output_tokens`, `cost_usd_estimate` |
| `awaiting_confirmation` | Last line of `POST /scans` | `scan_id`, `dims`, `missing`, `confidence`, `confidence_level`, `evidence`, `size_options`, `images`, `identity`, `name`, `recalled` |
| `done` | Last line of `POST /scans/{id}/confirm` | `scan_id`, `fitbox_url`, `result_path` |
| `error` | Last line when the run failed | `scan_id`, `message` |

### scan

```json
{"type": "scan", "scan_id": "jybfXBWJ", "status": "running"}
```

### trace

`kind` is one of `node_start`, `tool_call`, `tool_result`, `decision`, `retry`, `warning`, `error`, `node_end`. `node` is a graph node, or `budget`, `recall`, `model3d` or `backend` for events from outside the graph.

```json
{"type": "trace", "scan_id": "jybfXBWJ", "seq": 2, "ts": "2026-12-01T23:00:49.952Z", "node": "fetch_page", "kind": "tool_call", "summary": "Fetching jysk.ge"}
{"type": "trace", "scan_id": "ssBIdQw2", "seq": 13, "ts": "2026-12-01T23:00:08.990Z", "node": "research_agent", "kind": "tool_call", "summary": "Searching the web: “Kingsmith ETD2 table dimensions walnut”"}
{"type": "trace", "scan_id": "ssBIdQw2", "seq": 18, "ts": "2026-12-01T23:00:20.102Z", "node": "research_agent", "kind": "tool_result", "summary": "Research agent (Sol) turn 1 done (tool_use, 2 searches, 1 page read)", "duration_ms": 16536, "input_tokens": 22687, "output_tokens": 374, "cost_usd_estimate": 0.058287}
{"type": "trace", "scan_id": "ssBIdQw2", "seq": 24, "ts": "2026-12-01T23:00:20.121Z", "node": "verifier", "kind": "decision", "summary": "Passed: 760 × 450 × 1080 mm (box), confidence 0.80 (medium): base: the page text read by AI 0.70, two independent sources agree +0.10"}
```

`input_tokens` counts every prompt token, cached ones included; `cost_usd_estimate` is the estimated price of that model call ([configuration.md](configuration.md#model-prices)).

### awaiting_confirmation

From `kingsmith-desk-research.json` (evidence shortened to two items):

```json
{
  "type": "awaiting_confirmation",
  "scan_id": "ssBIdQw2",
  "dims": {"shape": "box", "length_mm": 760.0, "width_mm": 450.0, "height_mm": 1080.0},
  "missing": [],
  "confidence": 0.8,
  "confidence_level": "medium",
  "evidence": [
    {"axis": "height", "value_mm": 1080.0, "method": "llm", "field": "page text",
     "evidence": "Mechanical 72 - 108 cm",
     "source_url": "https://zoommer.ge/leptopis-aqsesuarebi/xiaomi-kingsmith-pneumatic-height-adjustable-table-etd2-dark-walnut-p50703",
     "chosen": true, "min_mm": 720.0},
    {"axis": "width", "value_mm": 760.0, "method": "research", "field": "manufacturer's page",
     "evidence": "The 760 × 450 mm desktop provides practical space for a laptop, …",
     "source_url": "https://kingsmithwalkingpad.kz/products/etd2",
     "unit": "mm", "match": "exact", "source_kind": "manufacturer_page", "chosen": true,
     "note": "Width and depth describe the desktop; maximum adjustable height reported. …"}
  ],
  "size_options": [],
  "images": ["https://s3.zoommer.ge/site/bae566aa-9a3a-4320-8f1a-0530c184be45_Thumb.jpeg"],
  "identity": {"brand": "Xiaomi", "sku": "50703"},
  "name": "Xiaomi Kingsmith Pneumatic Height Adjustable Table ETD2 Dark Walnut",
  "recalled": null
}
```

Evidence items can also carry `packed`, `rejected` (the verifier dropped it, and why), `warning`, `to_check` (not used, but the form offers it), and `page_url` (for a drawing, the page the image is on). The full list is the `Candidate` type in `agent-service/app/graph/state.py` and `Evidence` in `frontend/lib/types.ts`.

### done

```json
{"type": "done", "scan_id": "jybfXBWJ", "fitbox_url": "https://nrofqbibwkpirwrihwyo.supabase.co/storage/v1/object/public/fitboxes/jybfXBWJ.glb", "result_path": "/r/jybfXBWJ"}
```

With `ENABLE_AUTO_3D`, the 3D model is queued just before this line; poll `GET /scans/{id}` for `model_status`.

### error

```json
{"type": "error", "scan_id": "jybfXBWJ", "message": "Something went wrong with this scan. Try again, or enter the dimensions yourself."}
```

The scan is marked `failed` (with the model usage it had so far). Details go to the backend's log, never to the browser.

## A full example in PowerShell

Against the local backend. For production, use `https://56-228-100-236.sslip.io` instead of `http://127.0.0.1:8765` (the ngrok header is then harmless).

```powershell
$headers = @{ "ngrok-skip-browser-warning" = "true" }
$body = '{"url": "https://jysk.ge/product/dining-table-gribskov-%C3%B8120-oak-3640295/"}'
Invoke-WebRequest -Method Post -Uri http://127.0.0.1:8765/scans -Headers $headers `
    -ContentType "application/json" -Body $body -UseBasicParsing | Select-Object -ExpandProperty Content
```

`Invoke-WebRequest` waits for the whole stream and prints every line at the end. Take the `scan_id` from the first line, then confirm:

```powershell
$confirm = '{"shape": "cylinder", "dims": {"diameter_mm": 1200, "height_mm": 750}}'
Invoke-WebRequest -Method Post -Uri http://127.0.0.1:8765/scans/<scan_id>/confirm -Headers $headers `
    -ContentType "application/json" -Body $confirm -UseBasicParsing | Select-Object -ExpandProperty Content
```

Each run is a real scan. It may call OpenAI and counts against the daily budget.
