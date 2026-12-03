# TrueScale AI

Paste a product link from an online store, check the product's real dimensions, and see it in your room in AR at 1:1 scale.

TrueScale reads the store page and finds the product's size. It tells you where every number came from and how sure it is. You confirm or correct the size, and TrueScale builds a **Fit Box**: a see-through box (or cylinder) of exactly that size that your phone places on the floor in AR. When it can, it also builds a textured 3D model of the product from the store's photos, scaled to the same size.

It is a solo project for the AI Agents Builder Program (HIGGS × KIU).

## A short walkthrough

1. **Paste a link** on the home page, for example a dining table on jysk.ge.
2. **Watch it measure.** The scan page shows a live trace of every step: fetching the page, reading its structured data, searching the text, asking an AI model, searching the web, checking the result.
3. **Confirm the size.** A form shows the proposed size in centimetres, a confidence level (high, medium or low), and the evidence behind each number with a link to its source. Change any number, or pick another source, then confirm.
4. **See it at real size.** The result page shows the Fit Box in 3D. On a phone, "View in your room" opens AR (Scene Viewer on Android, Quick Look on iPhone). On a desktop, scan the QR code to open the same page on your phone. If a 3D model of the product can be built, it appears a minute or so later and you can switch between it and the Fit Box.

For example, `https://jysk.ge/product/dining-table-gribskov-%C3%B8120-oak-3640295/` gives a cylinder of ⌀1200 × 750 mm. The page says "დიამეტრი: 120 სმ, სიმაღლე: 75 სმ" (diameter, height), and the parser reads that line without any AI call.

## How it fits together

```mermaid
flowchart LR
    user([Browser or phone])
    subgraph vercel[Vercel]
        fe[Next.js frontend<br/>truescale-flax.vercel.app]
    end
    subgraph aws["AWS EC2, Singapore (Docker)"]
        caddy[Caddy<br/>HTTPS, ports 80 and 443]
        be[FastAPI + LangGraph backend<br/>port 8765, Docker network only]
        chromium[Headless Chromium<br/>Playwright]
    end
    subgraph supabase[Supabase, Singapore]
        pg[(Postgres<br/>scans, traces, checkpoints)]
        storage[(Storage<br/>fitboxes, models)]
    end
    openai[OpenAI Responses API<br/>gpt-6-luna, gpt-6.1-sol, web_search]
    hf[Hugging Face Space<br/>TRELLIS.2 image-to-3D]
    langsmith[LangSmith<br/>optional tracing]
    stores[Online stores]

    user --> fe
    user -- "API calls over https (lib/api.ts)<br/>56-228-100-236.sslip.io" --> caddy
    caddy --> be
    user -- "GLB files" --> storage
    be --> pg
    be --> storage
    be --> openai
    be --> hf
    be -.-> langsmith
    be -- "safe_fetch (SSRF guard)" --> stores
    chromium -- "guarded proxy" --> stores
    be --> chromium
```

- The **frontend** is a static-first Next.js app on Vercel. The browser calls the backend directly, through `frontend/lib/api.ts`.
- The **backend** runs in Docker on one AWS EC2 server in Singapore, next to the database. **Caddy** in front of it provides HTTPS; the backend's port isn't open to the internet. An ngrok tunnel to a backend on the developer's PC remains as a fallback ([docs/deployment.md](docs/deployment.md#fallback-ngrok)).
- **Supabase** holds the database and the GLB files. Phones download the 3D files straight from Supabase Storage, not through the backend.
- **OpenAI** provides the two models and web search. **Hugging Face** runs the image-to-3D model. **LangSmith** is used only when tracing is switched on.

See [docs/architecture.md](docs/architecture.md) for the full picture.

**Production:** the site is `https://truescale-flax.vercel.app` and the backend is `https://56-228-100-236.sslip.io` ([docs/deployment.md](docs/deployment.md)).

## Tech stack

| Part | Technology |
|---|---|
| Backend | Python 3.12, FastAPI, LangGraph (`AsyncPostgresSaver` checkpointer), psycopg 3 async pool, httpx, Playwright (Chromium), extruct and lxml, trimesh, Pillow, slowapi, tenacity; managed with uv |
| AI | OpenAI Responses API through the official SDK: `gpt-6-luna` (extraction, classification, simple judgments) and `gpt-6.1-sol` (research agent, same-product judge, dimension-drawing reader); built-in `web_search` tool |
| 3D | TRELLIS.2 on a Hugging Face Space (ZeroGPU) through `gradio_client` |
| Frontend | Next.js 16.4 (App Router, `cacheComponents`), React 19, Tailwind CSS 4, `@google/model-viewer`, `qrcode.react`, vitest; managed with pnpm |
| Data | Supabase Postgres and Supabase Storage (region ap-southeast-1) |
| Hosting | Vercel (frontend); AWS EC2 `t3.small` in Singapore with Docker Compose and Caddy (backend); ngrok static domain to a local backend as a fallback |

## Quick start (Windows PowerShell)

You need Python 3.12 with [uv](https://docs.astral.sh/uv/), Node.js with pnpm, and a Supabase project set up as in [docs/deployment.md](docs/deployment.md).

```powershell
# 1. Backend: install, configure, run
cd C:\Users\User\Desktop\Projects\truescale\agent-service
uv sync
uv run playwright install chromium
Copy-Item .env.example .env      # then fill in the values (see docs/configuration.md)
uv run --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8765 --loop asyncio:SelectorEventLoop --reload

# 2. Frontend (second terminal)
cd C:\Users\User\Desktop\Projects\truescale\frontend
pnpm install
pnpm dev

# 3. Check the backend (third terminal): prints {"ok":true}
curl.exe -m 5 http://127.0.0.1:8765/health
```

Open http://localhost:3000 and paste a product link.

Always start the backend with `--loop asyncio:SelectorEventLoop`: async psycopg can't run on Windows' default Proactor loop. Use `curl.exe`, not `curl`, which is a PowerShell alias. More in [docs/troubleshooting.md](docs/troubleshooting.md).

## Repository layout

```text
agent-service/        FastAPI + LangGraph backend (README inside)
  app/                the application, one package per concern
  sql/schema.sql      the database schema, run by hand in the Supabase SQL editor
  tests/              pytest suite (offline: fakes for the network, database and OpenAI)
frontend/             Next.js site (README inside)
scripts/              live checks, demo recording, fixtures, category norms, preflight
eval/                 evaluation set: urls.txt, saved pages (fixtures), runner, results
demo/                 demo URLs (urls.yaml) and recorded scans for replay (recordings/)
docs/                 documentation (private notes in docs/ are gitignored)
```

## Documentation

| Document | What it covers |
|---|---|
| [agent-service/README.md](agent-service/README.md) | Backend setup, run commands, tests, package layout |
| [frontend/README.md](frontend/README.md) | Frontend setup, pages, components, replay and offline builds |
| [docs/architecture.md](docs/architecture.md) | Components, data flow, the LangGraph graph, state, checkpointer, trace events |
| [docs/dimension-pipeline.md](docs/dimension-pipeline.md) | How sizes are found, verified and scored |
| [docs/3d-models.md](docs/3d-models.md) | The Fit Box and the automatic 3D model |
| [docs/api.md](docs/api.md) | Every endpoint, header, streamed line and error |
| [docs/configuration.md](docs/configuration.md) | Every environment variable, model prices |
| [docs/database.md](docs/database.md) | Tables, columns, Storage buckets, schema changes |
| [docs/cost-and-safety.md](docs/cost-and-safety.md) | Budgets, caps, rate limits, SSRF guard, retries |
| [docs/demo.md](docs/demo.md) | Recording demos, replay mode, the offline fallback, a pre-demo checklist |
| [docs/evaluation.md](docs/evaluation.md) | The evaluation set and how to run it |
| [docs/scripts.md](docs/scripts.md) | Every script, and which ones cost money |
| [docs/testing.md](docs/testing.md) | pytest and vitest, fakes, live checks |
| [docs/deployment.md](docs/deployment.md) | The backend on AWS (EC2, Docker, Caddy): setup, deploys, costs; Vercel; Supabase from zero; local development; the ngrok fallback |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Known problems and fixes |
| [docs/glossary.md](docs/glossary.md) | Project terms |

The demo's offline fallback (recorded scans replayed without internet) is described in [docs/demo.md](docs/demo.md).
