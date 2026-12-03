# Configuration

The backend reads its settings from environment variables when it starts (`agent-service/app/config.py`). In development they come from `agent-service/.env`, loaded with `uv run --env-file .env ...`. `agent-service/.env.example` lists every variable name and an example value; copy it to `.env` and fill it in.

In production (AWS) they come from `~/truescale/agent-service/.env` **on the server**: a copy of the local file sent with `scp`, locked with `chmod 600`, and loaded by Docker Compose (`env_file` in `compose.yaml`). On the server these lines must read `ALLOWED_ORIGINS=https://truescale-flax.vercel.app`, `DEV_FIXTURES=false` and `DEMO_REPLAY_ONLY=false` ([deployment.md](deployment.md#step-5-code-secrets-start)).

- **Restart the backend after any `.env` change.** `--reload` watches code only. On the server, run `docker compose up -d --force-recreate backend`: a plain `docker compose restart` doesn't reload `.env`.
- If a required variable is missing, or a value is invalid, the backend refuses to start. The error names the variable and the problem, never its value.
- Never print, copy or commit `.env` values. `.env` and `.env.*` are gitignored, except `.env.example`.

## Which default applies

Two "defaults" exist for some variables, and they differ:

- **config.py default**: what the backend uses when the variable is **missing** from the environment. This is the default that applies at runtime. An **empty** value also gets the default for `MAX_SCAN_USD`, `MODEL3D_SPACE`, `MODEL3D_TIMEOUT_S` and `MODEL3D_MAX_JOBS`. An empty true/false variable or an empty `ALLOWED_ORIGINS` stops the startup instead.
- **.env.example value**: what you get if you copy `.env.example` to `.env` and leave that line as it is.

For example, `ENABLE_AUTO_3D` is off when the variable is missing (config.py default `false`), but a `.env` copied from `.env.example` turns it on (`true`).

## Backend variables

"Secret" means the value must never reach the frontend, a `NEXT_PUBLIC_*` variable, a log or a commit.

| Variable | Required | config.py default (applies when missing) | .env.example value | What it does |
|---|---|---|---|---|
| `OPENAI_API_KEY` | **yes** · secret | — | empty | OpenAI API key for the Responses API (Luna, Sol, web search). |
| `DATABASE_URL` | **yes** · secret | — | empty | Postgres connection string: Supabase's **session pooler** URL. Used by the app's queries and the LangGraph checkpointer. |
| `SUPABASE_URL` | **yes** | — | empty | The project URL, e.g. `https://<project-id>.supabase.co`. Used to upload to and build public URLs for Storage. |
| `SUPABASE_SECRET_KEY` | **yes** · secret | — | empty | Supabase secret (service-role) key, sent only to Storage for uploads. |
| `DAILY_BUDGET_USD` | **yes** | — | empty | Estimated AI spend allowed per UTC day. A number ≥ 0; `0` turns every AI step off. See [cost-and-safety.md](cost-and-safety.md). |
| `ALLOWED_ORIGINS` | no | `http://localhost:3000` | `http://localhost:3000` | Comma-separated CORS origins. Must list at least one. On the AWS server it is exactly `https://truescale-flax.vercel.app` (no slash at the end). Locally keep `http://localhost:3000`, and add the Vercel domain only for the ngrok fallback. |
| `MAX_SCAN_USD` | no | `0.10` | `0.10` | Estimated AI spend allowed per scan (cache reads and writes and web searches included). A number ≥ 0. |
| `ENABLE_BROWSER` | no | `true` | `true` | Headless Chromium for 401/403 pages, JavaScript pages and the agent's `render_page`. Locally it needs `uv run playwright install chromium`; the Docker image ships Chromium with its Playwright base image. Off in `DEV_FIXTURES` mode. |
| `ENABLE_LOCAL_EMBEDDINGS` | no | `false` | `true` | Read and validated, but **not used** by any code yet (embeddings are a future feature). |
| `DEV_FIXTURES` | no | `false` | `false` | Development only: store pages are served from `eval/fixtures/` instead of the network, and the browser is off. A URL without a fixture is never fetched; the scan falls back to manual entry. Must be `false` on the AWS server: `eval/` isn't in the Docker image. |
| `LANGSMITH_TRACING` | no | `false` | `false` | Trace model calls and graph runs to LangSmith. When on, `LANGSMITH_API_KEY` is required. |
| `LANGSMITH_API_KEY` | only with tracing · secret | — | empty | LangSmith API key. Read by the LangSmith library. |
| `LANGSMITH_PROJECT` | no | — (not read by `config.py`; LangSmith picks its own default) | `truescale` | The LangSmith project. Read by the LangSmith library, not by `config.py`. |
| `HF_TOKEN` | only with auto 3D · secret | empty | empty | Hugging Face token for the 3D Space. Required when `ENABLE_AUTO_3D` is on. Never logged. |
| `ENABLE_AUTO_3D` | no | **`false`** | **`true`** | Build an automatic 3D model after each published scan ([3d-models.md](3d-models.md)). |
| `MODEL3D_SPACE` | no | `microsoft/TRELLIS.2` | `microsoft/TRELLIS.2` | The Hugging Face Space to call. |
| `MODEL3D_TIMEOUT_S` | no | `180` | `180` | Time limit in seconds for one generation (all three Space calls). Whole number ≥ 1. |
| `MODEL3D_MAX_JOBS` | no | `1` | `1` | 3D jobs running at once. Whole number ≥ 1. Up to 4 more wait. |
| `ENABLE_DIAGRAM_READER` | no | **`false`** | **`true`** | Gives the research agent the `read_dimension_diagram` tool (Sol vision on dimension drawings). |
| `DEMO_REPLAY_ONLY` | no | `false` | `false` | Offline fallback: no database, OpenAI or Storage connections; only recorded demo scans are served ([demo.md](demo.md)). |

Accepted spellings for true/false: `true`, `1`, `yes`, `on` and `false`, `0`, `no`, `off` (any case). Anything else stops the startup with "`<NAME>` must be true or false."

### Rules checked at startup

- All five required variables are present and non-empty.
- `DAILY_BUDGET_USD` and `MAX_SCAN_USD` are numbers and not negative.
- `MODEL3D_TIMEOUT_S` and `MODEL3D_MAX_JOBS` are whole numbers of at least 1.
- `ALLOWED_ORIGINS` lists at least one origin.
- `LANGSMITH_TRACING=true` needs `LANGSMITH_API_KEY`.
- `ENABLE_AUTO_3D=true` needs `HF_TOKEN`.

`DEMO_REPLAY_ONLY=true` still needs the five required variables to be set, because they are checked before anything else, even though it never connects to those services. Any non-empty placeholder satisfies the check.

## Frontend variables

These are build-time variables: Next.js inlines them into the JavaScript sent to browsers, so **they are public**. Set them in `frontend/.env.local` locally and in the Vercel project for deployments.

| Variable | Default | What it does |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | `http://127.0.0.1:8765` | Backend base URL. Locally leave it unset (the default). On Vercel: `https://56-228-100-236.sslip.io`, type **Config** (a `NEXT_PUBLIC_` variable can't be a Secret), for Production and Preview. In the ngrok fallback: `https://quotation-labrador-scolding.ngrok-free.dev`. A change needs a redeploy ([deployment.md](deployment.md#frontend-vercel)). |
| `NEXT_PUBLIC_OFFLINE` | unset | `1` makes replayed scans load their GLBs from `frontend/public/demo/` ([demo.md](demo.md)). |

`OPENAI_API_KEY`, `DATABASE_URL`, `SUPABASE_SECRET_KEY`, `LANGSMITH_API_KEY` and `HF_TOKEN` must **never** go into the frontend or any `NEXT_PUBLIC_*` variable.

## Model prices

`app/config.py` holds the price table used to estimate every model call's cost. The per-scan cap, the daily budget, the trace's cost figures and the evaluation reports all use these estimates.

```python
MODEL_PRICES = {
    "gpt-6-luna":  ModelPrice(input=0.10, output=0.50,  cache_write=0.125, cache_read=0.01),
    "gpt-6.1-sol": ModelPrice(input=2.00, output=10.00, cache_write=2.50,  cache_read=0.10),
}
WEB_SEARCH_USD_PER_1K = 10.00
PRICES_CONFIRMED = True
```

| Model | Input | Output | Cache write | Cache read |
|---|---|---|---|---|
| `gpt-6-luna` | $0.10 | $0.50 | $0.125 | $0.01 |
| `gpt-6.1-sol` | $2.00 | $10.00 | $2.50 | $0.10 |

Prices are US dollars per million tokens. Web search costs $10.00 per 1,000 billed search calls; the content it returns is billed as tokens at the model's rates. Only "search" actions are billed per call, not page opens or in-page finds.

How one call is priced (`estimate_cost` in `app/llm/client.py`):

```text
cost = (uncached input × input + output × output
        + cache writes × cache_write + cache reads × cache_read) / 1,000,000
       + billed web searches × 10.00 / 1000
```

Output includes reasoning tokens. Prompts over 272K input tokens cost more, but scans trim page text far below that, so only the standard rate is listed.

The prices were checked against OpenAI's model pages on 2026-12-02. When OpenAI changes them:

1. Update `MODEL_PRICES` (and `WEB_SEARCH_USD_PER_1K` if needed).
2. Set `PRICES_CONFIRMED = False` while they are unchecked. Everything that creates the OpenAI client then logs "Model prices in app/config.py need checking": the backend at startup, and the scripts that call OpenAI (`luna_extract.py`, `read_diagram.py`, `research_scan.py`, `eval/run_eval.py`).
3. Set it back to `True` once checked.

The app's runtime models are exactly `gpt-6-luna` and `gpt-6.1-sol` (`LUNA` and `SOL` in `app/llm/client.py`). No other model name belongs in app code.

## Fixed limits in code

Some limits are constants, not environment variables. They are listed in [cost-and-safety.md](cost-and-safety.md): per-scan tool calls, web calls, time and tokens; rate limits; fetch sizes and timeouts.
