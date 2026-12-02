# Testing

Every piece of backend logic has pytest tests. The frontend has a few vitest unit tests and ESLint. None of the default tests call OpenAI, Hugging Face, Supabase or a real store.

## Commands (Windows PowerShell)

```powershell
# Backend: from agent-service/
cd C:\Users\User\Desktop\Projects\truescale\agent-service
uv run pytest
uv run pytest tests/test_regex_dims.py          # one file
uv run pytest -k "packed"                       # tests whose name matches

# Backend: the database tests, against the real database (rolled back)
uv run --env-file .env pytest tests/test_db_integration.py

# Frontend: from frontend/
cd C:\Users\User\Desktop\Projects\truescale\frontend
pnpm lint
pnpm test
```

## Backend tests

`agent-service/tests/` holds 53 test files. A normal run collects about 1,340 tests (counting parametrized cases). 7 are skipped: the 6 database tests (no `DATABASE_URL` without `--env-file .env`) and one note listing the fixtures not yet verified by hand. pytest runs from `agent-service/` with `testpaths = ["tests"]` and `pythonpath = ["."]`, so tests import `app.*` directly. The dev dependencies are `pytest` and `pyyaml` (`uv add --dev <package>` to add one). Async code is tested with `asyncio.run` inside plain test functions, with no pytest plugin.

What they cover, by area:

| Area | Files |
|---|---|
| Parsers | `test_regex_dims`, `test_jsonld`, `test_platforms`, `test_variants`, `test_door_depth`, `test_extended_size`, `test_identity`, `test_page_text`, `test_urls_dimensions`, `test_ingest` |
| Graph and nodes | `test_graph`, `test_graph_ingest`, `test_graph_dims`, `test_graph_recall`, `test_graph_research`, `test_graph_verify`, `test_graph_browser` |
| AI steps | `test_extract`, `test_research`, `test_research_diagram`, `test_diagram`, `test_llm_client`, `test_verify_judge` |
| Verifier and confidence | `test_verify_rules`, `test_verify_assess`, `test_verify_confidence`, `test_norms`, `test_confirmations` |
| Budget, retries, safety | `test_budget`, `test_retry`, `test_ssrf`, `test_access_code`, `test_browser`, `test_render_tool`, `test_config` |
| API and replay | `test_scans_api`, `test_replay`, `test_trace`, `test_record_demo` |
| 3D | `test_fitbox`, `test_scale_model`, `test_optimize_model`, `test_model3d_jobs`, `test_model3d_photos`, `test_model3d_provider`, `test_storage` |
| Database | `test_queries` (SQL shapes, no database), `test_db_integration` (real database) |
| Other | `test_langsmith`, `test_dev_fixtures`, `test_fixtures`, `test_run_eval` |

### Fakes

The real graph runs in tests with fakes in its `ScanContext`:

| File | Fakes |
|---|---|
| `tests/fakes.py` | `FakeWeb` (store pages and fetch errors by URL), `MemoryStore` (an in-memory scan store), `FakeNorms` (category catalog and classifier) |
| `tests/llm_fakes.py` | `FakeOpenAI`: answers `responses.create` and streamed `responses.stream` calls (the research agent streams) with scripted replies built as the OpenAI SDK's own `Response` objects, so the client code parses them as it would real ones |
| `tests/model_fakes.py` | `FakeFiles` (Storage), `FakeProvider` (a 3D service), and synthetic textured GLBs |
| `tests/glb_io.py` | Helpers to read GLBs back and check their size and material |

### Tests that need something extra

- **`test_db_integration.py`** runs queries against the real database inside transactions that always roll back. It is skipped unless `DATABASE_URL` is set, and needs `sql/schema.sql` applied. `uv run pytest` alone doesn't load `.env`, so it is normally skipped. Run it with `--env-file .env` as shown above.
- **`test_browser_render.py`** starts real headless Chromium against a local test server (a few seconds). It needs `uv run playwright install chromium`. It also checks that the SSRF proxy blocks `127.0.0.1` and that images are skipped.
- **`test_fixtures.py`** runs the parsers on every saved page in `eval/fixtures/`. It reports entries in `expected.yaml` not yet verified as a skipped test ([evaluation.md](evaluation.md#the-fixture-snapshot-test)).

## Frontend tests

```powershell
cd C:\Users\User\Desktop\Projects\truescale\frontend
pnpm lint   # ESLint: eslint-config-next core-web-vitals and typescript rules
pnpm test   # vitest run
```

| File | What it tests |
|---|---|
| `lib/demo.test.ts` | Reading `?replay=1` / `?replay=0`, and which GLB URLs the result page uses online and offline |
| `lib/model-status.test.ts` | When the result page polls, whether the viewer shows the Fit Box or the 3D model, and the 3D model status line |

`pnpm build` also type-checks the app.

## Live checks (cost money)

These aren't tests, but they check the AI steps against the real services. They are listed with their costs in [scripts.md](scripts.md):

- `luna_extract.py`;
- `read_diagram.py`;
- `research_scan.py`;
- `model3d_live.py`;
- `eval/run_eval.py`.

## Before you push

From `agent-service/`, `uv run pytest`. From `frontend/`, `pnpm lint` and `pnpm test`. All must pass.
