# Running the demo

How to show TrueScale live, how to record the demo URLs, and how to run the demo with no internet at all.

## The demo URLs

They are listed in `demo/urls.yaml`. Each entry has a `slug`, the `url` exactly as it will be pasted, and optionally `rescan` (default `true`) and a `confirm` size in millimetres.

| Slug | What it shows |
|---|---|
| `alta-samsung-fridge` | Dimensions on the page: the fast deterministic path, no AI call during the scan (the 3D job afterwards used Luna to pick the photo). A 1.85 m fridge reads well in AR. |
| `kingsmith-desk-research` | The research agent at work. The page gives only "height 72 - 108 cm"; Sol finds the 760 × 450 mm desktop on the manufacturer's site. Result: 760 × 450 × 1080 mm, confidence 0.80. |
| `jysk-round-table` | A round product from a Georgian store: a cylinder Fit Box, ⌀1200 × 750 mm. The page also lists the flat-pack size (127 × 127 × 27 cm), a packed-size trap the parser leaves out. Its current recording has **no 3D model** ("Hugging Face GPU quota used up for today"), so the replayed result page shows only the Fit Box; record it again with quota to add one. |

Slugs are lower-case letters, digits and dashes, at most 27 characters. A slug names everything that belongs to it:

- the recording: `demo/recordings/<slug>.json`;
- the replayed scan id: `demo-<slug>`;
- the offline GLBs: `frontend/public/demo/<slug>.glb` and `<slug>.model.glb`.

## A live demo (online)

The live demo uses the production backend on AWS (`https://56-228-100-236.sslip.io`, see [deployment.md](deployment.md)). Nothing needs to be started on the PC.

1. If the EC2 instance was stopped to save credits, start it in the EC2 console (**Instance state** → **Start**). The containers start by themselves.
2. Run the pre-flight checks ([below](#pre-flight-checks)). Check 3 confirms the AWS backend answers.
3. Open `https://truescale-flax.vercel.app`, paste a demo URL and walk through:
   - the live trace (each graph step, searches, costs);
   - the confirm form, with the confidence and where each number came from;
   - the result page: the Fit Box in 3D, the QR code, and AR on a phone. Switch to the 3D model if it's ready.

Don't deploy new code on Demo Day: a rebuild restarts the backend and loses any running scan or 3D job.

**Stores may block AWS addresses.** Some bot protection treats data-center IPs as suspicious, so a store that works from the PC may answer 403 or 429 from AWS. Before Demo Day, run every live demo link on the deployed site (which uses the AWS backend) and check the scan still finds the size. If a store blocks AWS, use replay mode for that link. Replay isn't affected.

If the AWS server can't be used on the day, switch to the ngrok fallback ([deployment.md](deployment.md#fallback-ngrok)): it needs a Vercel redeploy, so do it well before going on stage.

## Replay mode (online)

Replay streams a recorded scan with its original timing instead of running the graph. Nothing is fetched, no model is called, and nothing costs money.

- Open the paste page with `?replay=1`, for example `https://truescale-flax.vercel.app/?replay=1`. The flag is kept for that browser tab and removed from the address bar. `?replay=0` turns it off.
- While it's on, every request sends `x-demo-replay: 1`. A pasted URL whose canonical form matches a recording replays it. **Any other link runs the real graph**.
- The replayed scan's confirm and result page are answered from the same recording, whatever size is confirmed.
- On the result page, the GLBs come from the recording's Supabase URLs. In an offline build they come from `frontend/public/demo/` instead.

Replay needs no database or OpenAI, but the Supabase GLBs do need the internet.

The backend reads the recordings from its own `demo/recordings/` folder. On AWS that folder is copied into the Docker image at build time (`/srv/demo/recordings`). So after recording new demos, commit and push `demo/recordings/*.json`, then redeploy on the server (`git pull && docker compose up -d --build`, [deployment.md](deployment.md#redeploying-new-code)). Until then the production backend replays the old recordings.

## Recording the demo URLs

Record the day before, online, with a local backend running **normally** (not `DEMO_REPLAY_ONLY`), in a second PowerShell window:

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
uv run --env-file .env python ..\scripts\record_demo.py
```

- `record_demo.py jysk-round-table alta-samsung-fridge` records only those slugs.
- `--no-db` skips the `demo_recordings` upsert.
- `--api <url>` points at another backend (default `http://127.0.0.1:8765`). `--api https://56-228-100-236.sslip.io` records through the production backend on AWS instead, which also tests the links from an AWS address. The recordings, the `demo_recordings` upsert and the GLB downloads still happen on the PC.
- `--model-wait 300` sets how long to wait for the 3D model, in seconds (300 is the default).

For each entry the script does what the browser does:

1. `POST /scans`, and reads the stream up to `awaiting_confirmation`.
2. `POST /scans/{id}/confirm` with the entry's `confirm` size, or else the proposed one. The recording fails if a side is missing.
3. Polls `GET /scans/{id}` until the 3D model is finished, and keeps that view as the result.

It then:

- writes `demo/recordings/<slug>.json`, with each line's time since the request was sent;
- upserts the same events and result into the `demo_recordings` table (unless `--no-db`);
- downloads the Fit Box, and the 3D model if one is ready, to `frontend/public/demo/<slug>.glb` and `<slug>.model.glb`.

For replay on the deployed site, push the new recordings and redeploy the AWS backend ([Replay mode](#replay-mode-online)).

**Each URL is a real scan.** It costs OpenAI credits, counts against the daily budget, and may use Hugging Face GPU quota. Entries default to `rescan: true`, so a saved result isn't reused and the recording shows the real path.

To record an **isurve.ge** URL, start the backend with `DEV_FIXTURES=true`, so the page comes from `eval/fixtures/` (isurve.ge blocks after one request; see [evaluation.md](evaluation.md#isurvege)).

### The GLB files are not in git

`*.glb` is gitignored, so the files in `frontend/public/demo/` **exist only on the machine that recorded them**. The recordings in `demo/recordings/` are committed, but their offline GLBs are not. On the presenting machine, run `record_demo.py` before building the offline frontend. Otherwise the offline result page has no 3D files to load. `scripts/preflight.ps1` checks they are there.

## Offline fallback (no internet)

Replay reads `demo/recordings/*.json`, and the offline build loads the GLBs from `frontend/public/demo/`. So the whole demo can run without internet, Supabase or OpenAI.

**1. Record the demo URLs** (online, the day before), as above.

**2. Build the frontend in offline mode** (online: `next/font` downloads the fonts at build time):

```powershell
cd C:\Users\User\Desktop\Projects\truescale\frontend
$env:NEXT_PUBLIC_OFFLINE = "1"
$env:NEXT_PUBLIC_API_URL = "http://127.0.0.1:8765"
pnpm build
Remove-Item Env:NEXT_PUBLIC_OFFLINE, Env:NEXT_PUBLIC_API_URL
```

**3. On stage, without internet: the backend serving replays only** (terminal 1):

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
$env:DEMO_REPLAY_ONLY = "true"
$env:ALLOWED_ORIGINS = "http://localhost:3000"
uv run --offline --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8765 --loop asyncio:SelectorEventLoop
```

`--offline` stops uv from reaching the package index. `DEMO_REPLAY_ONLY` opens no database, OpenAI, Storage or browser connections. The `$env:` values take precedence over `.env`: `uv run --env-file` doesn't override variables that are already set.

**4. The frontend** (terminal 2):

```powershell
cd C:\Users\User\Desktop\Projects\truescale\frontend
pnpm start
```

Open http://localhost:3000 and paste a demo URL. In this mode every request is a replay. Any other link gets "This server only replays the recorded demo links right now." (HTTP 503).

- AR on a phone needs the phone to reach the site, so show the AR moment from the backup video.
- Rehearse once with Wi-Fi off.
- Close terminal 1 afterwards: the `$env:` values last only for that terminal.

## Pre-flight checks

`scripts/preflight.ps1` runs eight checks and prints one PASS, FAIL or SKIP line for each:

1. the local backend's `/health` (SKIP when no local backend is running);
2. the database, through `/health/db`: through the local backend if one is running, otherwise through the public URL;
3. the public backend's `/health` returns JSON (default `-PublicUrl`: the AWS backend, `https://56-228-100-236.sslip.io`);
4. the Vercel site;
5. the demo GLBs in Supabase Storage;
6. the replay recordings;
7. the offline GLBs in `frontend/public/demo/`;
8. that the local backend was started without `--reload` (SKIP when no local backend is running; the AWS backend never uses `--reload`).

In PowerShell, on the PC:

```powershell
cd C:\Users\User\Desktop\Projects\truescale
powershell -ExecutionPolicy Bypass -File scripts\preflight.ps1

# The ngrok fallback instead (local backend and ngrok running):
powershell -ExecutionPolicy Bypass -File scripts\preflight.ps1 -PublicUrl https://quotation-labrador-scolding.ngrok-free.dev
```

The exit code is the number of failed checks (0 means all passed). A SKIP isn't a failure. Optional parameters: `-Backend`, `-PublicUrl`, `-SiteUrl`, `-TimeoutSec`.

## Before the demo

- Record the demo URLs on the presenting machine while there's OpenAI budget and Hugging Face quota.
- Test every live demo link from AWS on the deployed site (stores may block AWS addresses; see [above](#a-live-demo-online)).
- Seed the category norms if they're empty ([scripts.md](scripts.md)), then restart the backend on the server. Otherwise the trace says "No category norms yet".
- Make sure the AWS instance is running and `preflight.ps1` passes. Don't deploy on the day.
- If you used the ngrok fallback: run the local backend without `--reload`, and stop ngrok when you're done.
