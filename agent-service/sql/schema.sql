-- TrueScale schema (plan section 6). Run in the Supabase SQL editor.
-- Idempotent: safe to run again; it never drops or changes existing data.
-- LangGraph checkpoint tables are created by AsyncPostgresSaver.setup(), not here.
-- confirmations.title_embedding (pgvector) is a stretch item and is left out.

-- Scans: one row per pasted URL. id is a short public id made by the backend.
-- status: running | awaiting_confirmation | done | failed
create table if not exists public.scans (
    id                text primary key,
    url               text not null,
    canonical_url     text not null,
    domain            text not null,
    status            text not null default 'running',
    identity          jsonb,
    dims              jsonb,
    confidence        real check (confidence between 0 and 1),
    confirmed         jsonb,
    fitbox_url        text,
    model_url         text,
    input_tokens      integer not null default 0,
    output_tokens     integer not null default 0,
    cost_usd_estimate numeric(12, 6) not null default 0,
    created_at        timestamptz not null default now()
);

create index if not exists scans_canonical_url_idx
    on public.scans (canonical_url, created_at desc);

-- Automatic 3D model from the store's photos (app/model3d/), built after publish.
-- model_status: null (feature off) | queued | generating | ready | failed | skipped
-- model_error: the one-line reason shown when failed or skipped
-- model_stretch: {"x", "y", "z"}: how far each axis bent to fit the confirmed size
alter table public.scans
    add column if not exists model_status text
        check (model_status in ('queued', 'generating', 'ready', 'failed', 'skipped')),
    add column if not exists model_error text,
    add column if not exists model_source_image text,
    add column if not exists model_stretch jsonb;

create index if not exists scans_model_pending_idx
    on public.scans (model_status) where model_status in ('queued', 'generating');

-- Trace events: streamed to the UI and saved for reconnects and replay (plan 3.7).
create table if not exists public.trace_events (
    id                bigint generated always as identity primary key,
    scan_id           text not null references public.scans (id) on delete cascade,
    seq               integer not null,
    ts                timestamptz not null default now(),
    node              text not null,
    kind              text not null check (kind in (
                          'node_start', 'tool_call', 'tool_result', 'decision',
                          'retry', 'warning', 'error', 'node_end')),
    summary           text not null,
    duration_ms       integer,
    input_tokens      integer,
    output_tokens     integer,
    cost_usd_estimate numeric(12, 6)
);

-- Unique, so a retried background write can't duplicate an event.
create unique index if not exists trace_events_scan_seq_idx
    on public.trace_events (scan_id, seq);

-- Category norms: plausible dimension ranges per product category (plan 4).
-- id is a stable slug (e.g. 'inflatable_pool') so the seed script can upsert.
create table if not exists public.category_norms (
    id           text primary key,
    name         text not null,
    description  text,
    shape        text not null check (shape in ('box', 'cylinder')),
    min_mm       jsonb not null,
    max_mm       jsonb not null,
    aspect_rules jsonb
);

-- Confirmations: dimensions a user confirmed; reused for the same URL or model.
-- Kept when the scan is deleted (scan_id becomes null).
create table if not exists public.confirmations (
    id            bigint generated always as identity primary key,
    scan_id       text references public.scans (id) on delete set null,
    canonical_url text not null,
    identifier    text,
    title         text,
    category_id   text references public.category_norms (id) on delete set null,
    dims          jsonb not null,
    source_method text not null,
    source_url    text,
    created_at    timestamptz not null default now()
);

create index if not exists confirmations_identifier_idx
    on public.confirmations (identifier);
-- Past-confirmation lookups compare identifiers without case (app/rag/confirmations.py).
create index if not exists confirmations_identifier_upper_idx
    on public.confirmations (upper(identifier));
create index if not exists confirmations_canonical_url_idx
    on public.confirmations (canonical_url);
create index if not exists confirmations_scan_id_idx
    on public.confirmations (scan_id);

-- Daily usage: the daily spend cap sums into this (plan 3.8).
create table if not exists public.daily_usage (
    date              date primary key,
    scans             integer not null default 0,
    input_tokens      bigint not null default 0,
    output_tokens     bigint not null default 0,
    cost_usd_estimate numeric(12, 6) not null default 0
);

-- Demo recordings: traces replayed in replay mode (plan 10).
create table if not exists public.demo_recordings (
    id         bigint generated always as identity primary key,
    url        text not null unique,
    events     jsonb not null,
    result     jsonb,
    created_at timestamptz not null default now()
);

-- Only the backend touches these tables. It connects through DATABASE_URL as
-- the postgres role, which owns them, so RLS doesn't restrict it. Enabling RLS
-- with no policies blocks the public Data API (anon and authenticated keys).
alter table public.scans           enable row level security;
alter table public.trace_events    enable row level security;
alter table public.category_norms  enable row level security;
alter table public.confirmations   enable row level security;
alter table public.daily_usage     enable row level security;
alter table public.demo_recordings enable row level security;
