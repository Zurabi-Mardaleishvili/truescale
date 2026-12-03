# agent-service: the TrueScale backend

A FastAPI app that runs a LangGraph pipeline to find a product's dimensions, pauses for the user to confirm them, and builds the Fit Box GLB. Locally it listens on `127.0.0.1:8765` only. In production it runs from this folder's `Dockerfile` on AWS EC2, behind Caddy at `https://56-228-100-236.sslip.io`; a local backend behind ngrok is the fallback ([../docs/deployment.md](../docs/deployment.md)).

## Setup

You need Python 3.12 and [uv](https://docs.astral.sh/uv/). All commands are Windows PowerShell.

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
uv sync                              # creates .venv with the app and dev dependencies
uv run playwright install chromium   # the headless browser (ENABLE_BROWSER)
Copy-Item .env.example .env          # then fill in the values
```

Every variable is described in [../docs/configuration.md](../docs/configuration.md). Five are required: `OPENAI_API_KEY`, `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY` and `DAILY_BUDGET_USD`. The app refuses to start without them and names the missing ones (never their values).

The database needs the schema from `sql/schema.sql`, run by hand in the Supabase SQL editor ([../docs/database.md](../docs/database.md)). LangGraph's checkpoint tables are created automatically at startup.

## Run

```powershell
# Development: restarts when code changes
uv run --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8765 --loop asyncio:SelectorEventLoop --reload

# Rehearsals, recording demos and the ngrok fallback: no --reload
uv run --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8765 --loop asyncio:SelectorEventLoop
```

- Always pass `--loop asyncio:SelectorEventLoop`. Async psycopg can't run on Windows' default Proactor loop. Playwright needs a Proactor loop, so it gets its own loop in a background thread (`app/tools/browser.py`).
- `--reload` watches code only. Restart the backend after any `.env` change.
- Use `127.0.0.1`, not `localhost`.

Check that it is up:

```powershell
curl.exe -m 5 http://127.0.0.1:8765/health     # {"ok":true}
```

`GET /health/db` also checks the database ([../docs/api.md](../docs/api.md)).

## Tests

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
uv run pytest
```

The suite runs offline: the network, the database, OpenAI and Hugging Face are replaced by fakes. A few tests start a real headless Chromium against a local test server. The database integration tests skip themselves unless `DATABASE_URL` is set. Details in [../docs/testing.md](../docs/testing.md).

## Adding packages

```powershell
uv add <package>          # runtime dependency
uv add --dev <package>    # development only (e.g. pytest)
```

There is no `requirements.txt`. The `Dockerfile`, used in production, installs the exact versions from `uv.lock` (`uv sync --frozen --no-dev --no-install-project`), so `uv add` is all a new package needs. Commit `pyproject.toml` and `uv.lock` together.

## Docker (production)

The `Dockerfile` builds the production image. Build it from the **repository root**, because it also copies `demo/recordings` for replay mode:

- base image `mcr.microsoft.com/playwright/python:v1.65.2-noble`, which ships Chromium. Its version must equal `playwright` in `uv.lock` (now 1.65.2); change both together;
- `app/` goes to `/srv/agent-service/app` and `demo/recordings` to `/srv/demo/recordings`, the repository's layout;
- `uvicorn app.main:app --host 0.0.0.0 --port 8765`, without `--loop` (Linux's default loop works for psycopg and Playwright) and without `--reload`.

On the server it runs through `compose.yaml` at the repository root, with Caddy in front ([../docs/deployment.md](../docs/deployment.md#what-runs-on-the-server)).

## Package layout

`app/` has 14 packages plus two modules:

| Path | What it holds |
|---|---|
| `app/main.py` | The FastAPI app: lifespan (pool, checkpointer, trace sink, daily budget, OpenAI client, 3D jobs), CORS, `/health`, `/health/db` |
| `app/config.py` | Typed settings from environment variables; model prices (`MODEL_PRICES`, `PRICES_CONFIRMED`) |
| `app/api/` | The `/scans` endpoints (`scans.py`) and the service that runs the graph and turns it into NDJSON lines (`runs.py`) |
| `app/budget/` | Per-scan caps on model use (`scan.py`) and the daily spend cap (`daily.py`) |
| `app/db/` | The shared psycopg pool, the SQL queries, and the `ScanStore` interface over them |
| `app/demo/` | Replay mode: streams recorded demo scans from `demo/recordings/` |
| `app/geometry/` | Fit Box GLBs, fitting a generated 3D model to the confirmed size, and making it light enough for phones |
| `app/graph/` | The LangGraph graph: nodes, routing, state, context, retries, and the deterministic page rules (`ingest.py`) |
| `app/llm/` | The OpenAI client and cost tracking, Luna page extraction, the Sol research agent, the dimension-drawing reader |
| `app/model3d/` | Background jobs that build a 3D model from the store's photos, photo choice, the provider interface and the Hugging Face Space provider |
| `app/observability/` | Trace events (stream and background writer) and optional LangSmith tracing |
| `app/rag/` | Reusing confirmed sizes (`confirmations.py`) and category norms with the Luna classifier (`norms.py`) |
| `app/safety/` | Rate limits, the SSRF guard, and the guarded proxy for the browser |
| `app/storage/` | Uploads to and downloads from Supabase Storage |
| `app/tools/` | Safe fetching, headless browser, structured-data and platform parsers, regex dimensions, units, identity, variants, door depths, the agent's tools, dev fixtures |
| `app/verify/` | The verifier's rules, its decision, the LLM judge and the confidence score |

How the pieces work together: [../docs/architecture.md](../docs/architecture.md) and [../docs/dimension-pipeline.md](../docs/dimension-pipeline.md).
