# Database and storage

TrueScale uses one Supabase project (`nrofqbibwkpirwrihwyo`, region Singapore, ap-southeast-1) for Postgres and Storage. Only the backend connects to it. The frontend never talks to Supabase, except that browsers download the public GLB files from Storage.

## Applying the schema

The schema is plain SQL in `agent-service/sql/schema.sql`. There is no migration tool: run the file by hand.

1. Open the Supabase dashboard → **SQL Editor**.
2. Paste the whole of `agent-service/sql/schema.sql` and run it.

The file is **idempotent**: tables, indexes and columns use `if not exists`, and enabling row-level security again changes nothing. You can run it again after a change, and it never drops or changes existing data. A schema change goes into this file, then you run it again.

LangGraph's checkpoint tables are **not** in this file. `AsyncPostgresSaver.setup()` creates or migrates them every time the backend starts.

## Connection

- `DATABASE_URL` is Supabase's **session pooler** connection string. It is used by the app's queries and the LangGraph checkpointer.
- The backend opens one psycopg async pool (min 1, max 5 connections, autocommit, rows as dicts) at startup and shares it.
- It connects as the `postgres` role, which owns the tables.
- The database is far away, so each node does few round trips, and trace events are written in the background ([architecture.md](architecture.md#trace-events-from-a-node-to-the-screen)).

## Tables

### scans

One row per scan. The `id` is a short public id made by the backend (8 URL-safe characters; replays use `demo-<slug>` and are never stored).

| Column | Meaning |
|---|---|
| `id` | Primary key |
| `url`, `canonical_url`, `domain` | The pasted URL, its canonical form (used for lookups), the store's host |
| `status` | `running`, `awaiting_confirmation`, `done` or `failed` |
| `identity` | `{brand, model, mpn, gtin, sku}` as found on the page |
| `dims`, `confidence` | The proposed Fit Box and its score (0 to 1) |
| `confirmed` | The user's confirmed Fit Box (mm) |
| `fitbox_url` | Public URL of the Fit Box GLB |
| `model_url`, `model_status`, `model_error`, `model_source_image`, `model_stretch` | The automatic 3D model ([3d-models.md](3d-models.md)). `model_status` is `null` (feature off), `queued`, `generating`, `ready`, `failed` or `skipped`. |
| `input_tokens`, `output_tokens`, `cost_usd_estimate` | The scan's model use: saved when the scan pauses for confirmation or fails; the 3D model's photo pick adds to it later |
| `created_at` | When the scan started |

Status changes:

```text
running -> awaiting_confirmation -> running (confirm claimed it) -> done
   \______________________________________________________________-> failed
```

Startup marks scans `running` with no activity for 10 minutes as `failed`. They died with the old process.

### trace_events

Every step of a scan, as shown in the live trace.

| Column | Meaning |
|---|---|
| `scan_id`, `seq` | The scan and the event's number; `(scan_id, seq)` is unique, so a retried write can't duplicate an event |
| `ts`, `node`, `kind`, `summary` | Time, graph node (or `budget`, `recall`, `model3d`, `backend`), kind, user-facing text |
| `duration_ms`, `input_tokens`, `output_tokens`, `cost_usd_estimate` | For node ends and model calls |

`kind` is one of `node_start`, `tool_call`, `tool_result`, `decision`, `retry`, `warning`, `error`, `node_end`. Rows are deleted with their scan.

### category_norms

Plausible size ranges per product category, used by the verifier ([dimension-pipeline.md](dimension-pipeline.md#category-norms)).

| Column | Meaning |
|---|---|
| `id`, `name`, `description` | E.g. `inflatable_pool`, "inflatable pool", a sentence for the classifier |
| `shape` | `box` or `cylinder`: the usual Fit Box |
| `min_mm`, `max_mm` | Per side, e.g. `{"diameter": 500, "height": 150}` |
| `aspect_rules` | E.g. `{"height/diameter": [0.08, 0.8]}` |

Fill it from `scripts/norms_draft.yaml` with `scripts/seed_norms.py --insert` ([scripts.md](scripts.md)). The backend loads it once at startup, so restart after changing it. When it is empty, the verifier skips plausibility checks ("No category norms yet: size plausibility not checked").

### confirmations

Every size a user confirmed. A later scan of the same page or model reuses it ([dimension-pipeline.md](dimension-pipeline.md#5-recall-of-earlier-confirmations)).

| Column | Meaning |
|---|---|
| `scan_id` | The scan that confirmed it; becomes `null` if that scan is deleted, so the confirmation is kept |
| `canonical_url` | For reuse by URL |
| `identifier` | The most specific of GTIN, MPN and model number, for reuse by identifier (compared upper-case) |
| `title`, `category_id` | Product name and category |
| `dims` | The confirmed Fit Box (mm) |
| `source_method` | Where the size came from: the page's methods joined with `+` (e.g. `regex`, `llm+research`), `user` when the user typed or changed it, or the reused confirmation's method |
| `source_url` | The evidence URL, when there is one |

### daily_usage

One row per UTC day: `scans`, `input_tokens`, `output_tokens` and `cost_usd_estimate`. The daily budget check sums into this ([cost-and-safety.md](cost-and-safety.md#daily-budget)). At the start of each scan, one upsert counts the scan and returns the day's cost so far. Each model call's tokens and cost are added in memory and written by a background task, combined per day.

### demo_recordings

`url` (unique), `events`, `result`, `created_at`. Only `scripts/record_demo.py` writes to it (an upsert per URL, skipped with `--no-db`), as a copy of each recording in the database. Replay mode reads the JSON files in `demo/recordings/`, not this table ([demo.md](demo.md)).

### LangGraph checkpoint tables

Created by `checkpointer.setup()`. They hold each scan's graph state, keyed by `thread_id` = scan id. Checkpoints are written only when the graph pauses at `human_confirm` and when it ends. `GET /scans/{id}` reads the evidence, images and size options from them.

## Row-level security

RLS is **enabled with no policies** on all six tables. That blocks Supabase's public Data API (the anon and authenticated keys) from reading or writing them. The backend connects as `postgres`, which owns the tables, so RLS doesn't restrict it.

## pgvector

The `vector` extension is enabled in the Supabase project, but **no code uses it yet**: no table has a vector column, and reuse of earlier confirmations matches by URL and identifier only. The `ENABLE_LOCAL_EMBEDDINGS` setting is likewise read but unused.

## Storage

Two **public** buckets. Uploads use `SUPABASE_URL` and `SUPABASE_SECRET_KEY`, through Storage's REST API (`x-upsert: true`, content type `model/gltf-binary`), with up to 3 attempts on timeouts, 429 and 5xx.

| Bucket | Path | What |
|---|---|---|
| `fitboxes` | `<scan_id>.glb` | The Fit Box |
| `models` | `<scan_id>.glb` | The automatic 3D model, scaled to the confirmed size |
| `models` | `raw/<scan_id>.glb` | The same model before scaling, kept for reuse by later scans of the same product |

Public URLs have this form:

```text
https://nrofqbibwkpirwrihwyo.supabase.co/storage/v1/object/public/fitboxes/<scan_id>.glb
```

Browsers and phones download GLBs straight from Storage, never through the backend (Caddy on AWS, or the ngrok tunnel in the fallback). Create both buckets as public in the dashboard before the first scan.
