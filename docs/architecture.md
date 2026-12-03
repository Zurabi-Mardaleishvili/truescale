# Architecture

This page explains how TrueScale's parts fit together. It covers the components, the data flow of a scan, the LangGraph graph and its state, the checkpointer, and how trace events reach the browser.

## Components

| Component | Where it runs | Role |
|---|---|---|
| Frontend | Vercel (`truescale-flax.vercel.app`), or `pnpm dev` on port 3000 | Next.js site. Every backend call goes through `frontend/lib/api.ts`. |
| Backend | AWS EC2 in Singapore, in the `backend` Docker container (port 8765, reachable only inside Docker); locally `127.0.0.1:8765` | FastAPI app (`agent-service/app/main.py`) that runs the scan graph and the 3D model jobs. |
| Caddy | AWS EC2, in the `caddy` Docker container (ports 80 and 443) | HTTPS for `https://56-228-100-236.sslip.io` with an automatic Let's Encrypt certificate; proxies to the backend with `flush_interval -1` so the trace streams ([deployment.md](deployment.md)). In the fallback, ngrok takes its place for a backend on the developer's PC. |
| Headless Chromium | In the backend process (shipped with the Docker image's Playwright base; locally installed with `playwright install`) | Renders pages that need JavaScript. Runs on its own event loop in a thread; every connection goes through a guarded proxy. |
| Supabase Postgres | Supabase, Singapore (ap-southeast-1) | Scans, trace events, confirmations, category norms, daily usage, demo recordings, and LangGraph checkpoints ([database.md](database.md)). |
| Supabase Storage | Supabase | Public buckets `fitboxes` and `models`. Browsers and phones download GLBs straight from here. |
| OpenAI | OpenAI | Responses API: `gpt-6-luna`, `gpt-6.1-sol` and the built-in `web_search` tool. |
| Hugging Face Space | Hugging Face (ZeroGPU) | `microsoft/TRELLIS.2` turns a product photo into a textured 3D model ([3d-models.md](3d-models.md)). |
| LangSmith | LangSmith (optional) | Traces model calls and graph runs, only when `LANGSMITH_TRACING=true`. |

In production the backend runs in the same region as the database. Locally the database is far away (Singapore), so the backend keeps database round trips per node few, writes trace events from a background task, and writes the checkpoint only when the graph pauses or ends.

## What happens during a scan

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as FastAPI /scans
    participant G as LangGraph graph
    participant DB as Postgres
    participant S as Storage

    B->>API: POST /scans {url}
    API->>DB: insert scans row (status running)
    API->>DB: daily budget check + confirmation by URL (parallel)
    API-->>B: {"type":"scan", "scan_id"}
    API->>G: astream(input)
    G-->>API: trace events (custom stream)
    API-->>B: {"type":"trace", ...} per event
    G-->>API: interrupt at human_confirm (checkpoint written)
    API->>DB: scans.status = awaiting_confirmation
    API-->>B: {"type":"awaiting_confirmation", dims, evidence, ...}
    B->>API: POST /scans/{id}/confirm {shape, dims}
    API->>DB: claim (awaiting → running), last trace seq
    API->>G: astream(Command(resume=dims))
    G->>S: upload fitboxes/{id}.glb
    G->>DB: insert confirmation, scans.status = done
    API-->>B: {"type":"done", fitbox_url, result_path}
    B->>API: GET /scans/{id} (polling on /r/{id})
```

1. **POST /scans** creates the scan row and starts a background task that runs the graph. The response reads from a queue that this task fills. If the browser goes away (a reload), the run still finishes and saves its result, and `GET /scans/{id}` picks it up later.
2. Before the graph runs, the API checks the **daily AI budget** and looks for a **confirmed result for the same canonical URL** (unless the request asked for a rescan). Both lookups run at the same time.
3. The graph runs until it pauses at **`human_confirm`**. The API sends the pause's payload as the last line, `awaiting_confirmation`.
4. **POST /scans/{id}/confirm** atomically moves the scan from `awaiting_confirmation` back to `running` (so two confirms can't both resume it) and resumes the graph with the user's dimensions. The graph builds the Fit Box, uploads it and saves the result. The last line is `done`.
5. With `ENABLE_AUTO_3D`, the scan's 3D model job is queued just before `done`. It runs in the background, and the result page polls for it ([3d-models.md](3d-models.md)).

At startup, scans still `running` with no activity for 10 minutes are marked `failed`, because a run lives inside its process. 3D model jobs left `queued` or `generating` are marked `failed` too.

## The graph

The graph is built in `agent-service/app/graph/build.py`; the conditional edges are in `routing.py`.

```mermaid
flowchart TD
    START([START]) -->|"confirmed result for this URL<br/>(found by POST /scans)"| HC
    START -->|otherwise| FP[fetch_page]
    FP --> PS[parse_structured]
    PS -->|"use_past and the page has<br/>a GTIN, MPN or model"| RC[recall]
    PS -->|"complete dims"| VF[verifier]
    PS -->|"no dims or partial dims"| RA[research_agent]
    RC -->|"confirmed result for<br/>this identifier"| HC
    RC -->|"none, complete dims"| VF
    RC -->|"none, no or partial dims"| RA
    RA --> VF
    VF -->|"retry_research<br/>(at most 2 research rounds)"| RA
    VF -->|"otherwise"| HC
    HC{{"human_confirm<br/>interrupt: waits for the user"}} --> BF[build_fitbox]
    BF --> PB[publish]
    PB --> END([END])
```

| Node | File | What it does |
|---|---|---|
| `fetch_page` | `nodes/fetch.py` | Fetches the URL through `safe_fetch`, with a headless-browser fallback for 401/403 and for thin pages built by JavaScript. A page it can't read doesn't fail the scan: the user enters the size. |
| `parse_structured` | `nodes/parse.py` | Platform API, JSON-LD/microdata/Open Graph, regex on the page text, then Luna if nothing was found. Gathers the product identity. Drops the page HTML from the state. |
| `recall` | `nodes/recall.py` | Looks for a confirmed result with the same GTIN, MPN or model number. |
| `research_agent` | `nodes/research.py` | Sol with `web_search` (plus `render_page` and, if enabled, `read_dimension_diagram`) fills the missing sides. Skipped when the budget or the scan's caps don't allow it. |
| `verifier` | `nodes/verify.py` | Rules, the LLM judge, category norms and the computed confidence. Decides whether to send the scan back to research. |
| `human_confirm` | `nodes/confirm.py` | Calls LangGraph's `interrupt()` with what the confirm form needs; on resume it returns the user's dimensions. |
| `build_fitbox` | `nodes/fitbox.py` | Builds the Fit Box GLB from the confirmed millimetres. |
| `publish` | `nodes/publish.py` | Uploads the GLB to the `fitboxes` bucket (with retries), then saves the confirmation and marks the scan done. |

How each node finds and checks sizes is described in [dimension-pipeline.md](dimension-pipeline.md).

### The research loop and its limit

`research_agent` always goes to `verifier`. The verifier sends the scan back (`retry_research = true`) only when all of the following hold:

- it rejected something that research can fix: a misquote, a value that isn't in its quote, a source that names the wrong model or no model, or (while research can still look) a packed or extended size;
- fewer than 2 research rounds have run (`MAX_RESEARCH_ROUNDS = 2`);
- the scan is allowed to use AI and hasn't hit a cap.

"Still missing" or "nothing found" goes straight to `human_confirm`, because there is nothing specific to fix.

### The human_confirm interrupt

`human_confirm` calls `interrupt(payload)`. LangGraph saves a checkpoint and stops the run, and the API sends the payload to the browser. On `POST /scans/{id}/confirm`, the API resumes the same thread (`thread_id` = scan id) with `Command(resume=dims)`. LangGraph runs `human_confirm` again from the top, and `interrupt()` now returns the dimensions. That is why the node does nothing before `interrupt()`: no events, no writes.

## Graph state

`ScanState` (`app/graph/state.py`). All sizes are millimetres.

| Field | Meaning |
|---|---|
| `scan_id`, `url`, `canonical_url` | The scan and its link; the scan id is the checkpoint's `thread_id`. |
| `page` | Final URL, HTTP status, product name, up to 8 image URLs, `primary_image`, `rendered`. `html` exists only between `fetch_page` and `parse_structured`. |
| `identity` | `brand`, `model`, `mpn`, `gtin`, `sku` (whichever were found). |
| `candidates` | Every dimension value considered, with its source and the verifier's flags (the evidence panel). |
| `dims` | The proposed Fit Box: `{shape, length_mm, width_mm, height_mm}` or `{shape, diameter_mm, height_mm}`; may be partial. |
| `missing` | Fields still needed, e.g. `["height_mm"]`; `["shape"]` when the shape is unknown. |
| `size_options` | Sizes the page lists for different variants when none is tied to the selected one. |
| `confidence`, `confidence_level` | The computed score and `high`/`medium`/`low` ([dimension-pipeline.md](dimension-pipeline.md#confidence-score)). |
| `verifier_feedback`, `retry_research` | What research should fix, and whether to go back to it. |
| `source_texts` | Text of the pages that candidates quote, for the verifier's quote checks. Cleared before `human_confirm`, so it never reaches a checkpoint. |
| `research_rounds`, `research_log` | How many research rounds ran, and their searches, page reads, renders and drawings read (so a later round doesn't repeat them). |
| `category_id` | The product's category from the norms classifier, or `unknown`; set once per scan. |
| `use_past` | Look for a confirmed result by identifier (false on a rescan). |
| `recalled` | The confirmed result this scan reuses, if any: id, date, match (`url` or `identifier`), identifier, source. |
| `confirmed` | The user's dimensions after the interrupt. |
| `fitbox_glb` | The GLB bytes between `build_fitbox` and `publish`; `publish` clears it. |
| `fitbox_url` | The public URL of the uploaded Fit Box. |
| `llm_allowed` | False when the daily AI budget is used up: deterministic steps only. |
| `usage` | The scan's model use so far: calls, tokens, cache reads, cost, time, tool calls, web searches ([cost-and-safety.md](cost-and-safety.md)). |

Nodes reach the network and the database only through `ScanContext` (`app/graph/context.py`), passed to each run as LangGraph context. Tests run the real graph with fakes in its place.

## The checkpointer

- `AsyncPostgresSaver` from `langgraph-checkpoint-postgres`, on the same psycopg async pool the app uses (min 1, max 5 connections, autocommit, dict rows). `DATABASE_URL` points at Supabase's session pooler.
- `checkpointer.setup()` runs at every startup. It creates or migrates LangGraph's own tables; `sql/schema.sql` doesn't define them.
- Runs use `durability="exit"`, so a checkpoint is written once when the graph pauses at `human_confirm` and once when it ends, not after every node. That keeps round trips to Singapore few.
- `GET /scans/{id}` reads the evidence, images, missing fields and size options from the checkpoint (`graph.aget_state`). The 3D model job reads the confirmed size and photos from it too.
- Page HTML, page texts and GLB bytes are removed from the state before any checkpoint is written.

## Trace events: from a node to the screen

```mermaid
flowchart LR
    N["Node<br/>emit(writer, node, kind, summary)"] -->|LangGraph custom stream| R["ScanService<br/>(app/api/runs.py)"]
    R -->|"adds scan_id + seq"| Q[queue]
    Q -->|"NDJSON line {type: trace}"| B[Browser: TracePanel]
    R -->|"submit (never blocks)"| TS["TraceSink<br/>background task"]
    TS -->|"batches of up to 200"| DB[(trace_events)]
    DB -->|"GET /scans/{id}"| B2[Reload / result page]
```

- Nodes emit events through LangGraph's custom stream (`runtime.stream_writer`). The `@traced` decorator adds `node_start` and `node_end` (with `duration_ms`) around each node, and `error` if it raises.
- `ScanService` numbers each event (`seq`) and streams it to the browser at once. It also hands the event to the `TraceSink`, which writes batches from one background task. The stream never waits for the database. A failed batch is logged and dropped.
- Before a confirm resumes the graph, the API flushes the sink (up to 3 s) and continues numbering after the highest saved `seq`.
- Event kinds: `node_start`, `tool_call`, `tool_result`, `decision`, `retry`, `warning`, `error`, `node_end`. Summaries are short and user-facing (at most 300 characters); prompts, page text and tracebacks stay in the backend's own log (on AWS: `docker compose logs backend`).
- Model-call events carry `input_tokens`, `output_tokens` and `cost_usd_estimate` in the live stream. `GET /scans/{id}` returns only `seq`, `ts`, `node`, `kind`, `summary` and `duration_ms`, because anyone with the scan id can read it.
- Some events come from outside the graph: `budget` and `recall` notes before it runs, `human_confirm`'s "Waiting for you…" line, `model3d` progress from the 3D job, and `backend` errors written at startup for stale scans.

## LangSmith (optional)

With `LANGSMITH_TRACING=true` and a `LANGSMITH_API_KEY`, every `responses.create` call and LangGraph's node runs are traced to LangSmith (project `LANGSMITH_PROJECT`). The research agent's streamed calls are not wrapped. Before upload, inputs, outputs and errors are scrubbed of the secret `.env` values and of common secret patterns. If LangSmith rejects uploads with 401 or 403, tracing switches itself off for the rest of the process. With tracing off, a stray `LANGCHAIN_TRACING_V2` can't switch it on.
