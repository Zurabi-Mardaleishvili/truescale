# Scripts

Helper scripts live in `scripts/` (and the evaluation runner in `eval/`). The Python scripts import the backend's code, so run them **from `agent-service/`** with `uv run`. Pass `--env-file .env` only to scripts that need keys. `scripts\preflight.ps1` runs from the repository root.

## Which scripts spend money

| Script | Spends | Database | Purpose |
|---|---|---|---|
| `save_fixture.py` | Nothing (one or two requests to the store; none with `--offline`) | No | Save a store page as an evaluation fixture |
| `seed_norms.py` | Nothing | Only with `--insert` | Check and load the category norms |
| `luna_extract.py` | OpenAI: 1–2 Luna calls | No | Try the Luna page reader on a fixture |
| `read_diagram.py` | OpenAI: one Sol vision call per image | No | Try the dimension-drawing reader |
| `research_scan.py` | OpenAI: Luna and Sol calls and web searches, up to one scan's caps | No | One scan of a fixture through the real graph |
| `model3d_live.py` | Hugging Face ZeroGPU quota (about 1–2 minutes); a Luna call with `--luna` | No | Generate one 3D model end to end |
| `record_demo.py` | Real scans through the backend: OpenAI, the daily budget and HF quota | Writes (through the backend, and `demo_recordings`) | Record the demo URLs for replay |
| `eval/run_eval.py` | OpenAI, up to `--max-usd` (default $1.00) | No | Run the evaluation set |
| `preflight.ps1` | Nothing | Reads (`/health/db`) | Demo-day checks |

Scripts that call OpenAI directly (`luna_extract`, `read_diagram`, `research_scan`, `run_eval`) don't write to the database, so their calls are **not** counted in `daily_usage`. Their costs are estimates from the price table in `app/config.py`.

## save_fixture.py

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
uv run python ..\scripts\save_fixture.py <name> <url>
uv run python ..\scripts\save_fixture.py <name> <url> --offline
```

It saves the page in `eval/fixtures/`:

- `<name>.html.gz`;
- `<name>.api.json`, when the platform API was needed;
- `<name>.json`, with the snapshot of what the parsers find.

It also adds a blank entry to `expected.yaml`. `--offline` fetches nothing: it uses a browser-saved `<name>.html` or the existing `.html.gz`. Use `--offline` for isurve.ge and to refresh a snapshot. Details: [evaluation.md](evaluation.md#saving-a-fixture).

## seed_norms.py

```powershell
uv run python ..\scripts\seed_norms.py                           # check the draft, print a summary
uv run --env-file .env python ..\scripts\seed_norms.py --insert  # upsert into category_norms
```

- It checks `scripts/norms_draft.yaml` (80 categories).
- With `--insert`, it inserts or updates every entry by id in one transaction (needs `DATABASE_URL`). Rows the file no longer has are listed, not deleted, because `confirmations.category_id` points at them.
- **Restart the backend afterwards**: it reads the catalog once at startup. On AWS, run `docker compose restart backend` on the server ([deployment.md](deployment.md#day-to-day)).

`norms_draft.yaml` explains its own format at the top: sides in mm, `min_mm`/`max_mm` per side, `aspect_rules` as `"a/b": [min, max]`. Its ranges are deliberately generous; they catch unit mistakes, swapped axes and packed sizes.

## luna_extract.py

```powershell
uv run --env-file .env python ..\scripts\luna_extract.py isurve_wardrobe_is0012
```

Takes the page text the pipeline would give Luna from `eval/fixtures/<name>.html.gz` (the store isn't fetched) and runs the Luna page reader for real. That is one call, or two if the first answer fails validation. It prints what was found and the usage. Run it twice within 5 minutes to see the prompt cache. With `LANGSMITH_TRACING=true` the call is traced too.

## read_diagram.py

```powershell
uv run --env-file .env python ..\scripts\read_diagram.py https://cdn.example.com/desk-dimensions.png
uv run --env-file .env python ..\scripts\read_diagram.py C:\path\to\sofa.jpg --product "Acme Nova 3-seat sofa"
uv run --env-file .env python ..\scripts\read_diagram.py <image> --expect width=1200,depth=600,height=750
```

Each argument is an https image URL (downloaded through the SSRF guard) or a local file. Each image is scaled down to at most 1500 px on its long edge and read with one Sol call. The script prints:

- the text printed on the image;
- the candidates and the verifier's view of the unit;
- the evidence quote;
- the call's usage and cost.

`--expect` compares the result with known sizes in mm.

## research_scan.py

```powershell
uv run --env-file .env python ..\scripts\research_scan.py zoommer_kingsmith_desk
uv run --env-file .env python ..\scripts\research_scan.py mozaik_nonaro_table --dump ..\eval\runs
uv run --env-file .env python ..\scripts\research_scan.py ikea_lack_side_table --force-research
```

One scan of a saved fixture through the real graph, up to the confirmation pause. The page comes from the fixture, and `render_page` returns the fixture's text. Luna, Sol and web search are called for real, with the normal caps. It prints every trace event as it arrives, then:

- the size, evidence and confidence;
- the research rounds;
- each call's usage and cost.

Options:

- `--force-research` ignores the page's sizes so the research agent does the work, and ends with the error per side against `expected.yaml`.
- `--dump <dir>` saves the agent's transcripts as JSON.

## model3d_live.py

```powershell
uv run --env-file .env python ..\scripts\model3d_live.py jysk_gribskov_table
uv run --env-file .env python ..\scripts\model3d_live.py jysk_gribskov_table --luna
```

Runs the 3D model pipeline end to end on the real Hugging Face Space (`MODEL3D_SPACE`, with `HF_TOKEN`):

1. Reads the fixture's photo URLs and downloads up to 4 from the store's CDN.
2. Picks one: the heuristic, or Luna with `--luna`.
3. Generates the model and scales it to the size in `expected.yaml`.

It writes `eval/results/<fixture>.glb` (scaled) and `<fixture>.raw.glb`, and prints:

- the time per step;
- the stretch per axis;
- the file size.

Nothing is uploaded. Each run uses about 1–2 minutes of the daily ZeroGPU quota. **Don't use the isurve fixtures**: the photo downloads would hit isurve.ge.

## record_demo.py

```powershell
uv run --env-file .env python ..\scripts\record_demo.py
uv run --env-file .env python ..\scripts\record_demo.py jysk-round-table
uv run --env-file .env python ..\scripts\record_demo.py --no-db
```

Needs the backend running **normally** (not in `DEMO_REPLAY_ONLY` mode). It runs every entry of `demo/urls.yaml` through the backend like a browser:

1. scan, confirm, wait for the 3D model;
2. save `demo/recordings/<slug>.json`;
3. upsert the `demo_recordings` table (needs `DATABASE_URL`);
4. download the GLBs to `frontend/public/demo/`.

Options:

| Option | Default | Meaning |
|---|---|---|
| `--api <url>` | `http://127.0.0.1:8765` | The backend to use (`https://56-228-100-236.sslip.io` for the AWS backend) |
| `--model-wait <seconds>` | `300` | How long to wait for the 3D model |
| `--no-db` | off | Skip the `demo_recordings` upsert |

Needs `DATABASE_URL` for the table unless `--no-db` is passed (read from the environment, never printed). Every entry is a real scan. Details: [demo.md](demo.md#recording-the-demo-urls).

## eval/run_eval.py

```powershell
uv run --env-file .env python ..\eval\run_eval.py --max-usd 0.50 --only alta_samsung_fridge
```

See [evaluation.md](evaluation.md#running-the-evaluation).

## preflight.ps1

```powershell
cd C:\Users\User\Desktop\Projects\truescale
powershell -ExecutionPolicy Bypass -File scripts\preflight.ps1
```

Eight checks before a demo, each PASS, FAIL or SKIP. The exit code is the number of failures (a SKIP isn't one). See [demo.md](demo.md#pre-flight-checks).

- The public checks target the AWS backend by default (`-PublicUrl https://56-228-100-236.sslip.io`).
- The two local-backend checks (`/health` and "started without `--reload`") print SKIP when nothing listens on port 8765. The `/health/db` check then goes through the public URL.
- To check the ngrok fallback instead: `-PublicUrl https://quotation-labrador-scolding.ngrok-free.dev`.
