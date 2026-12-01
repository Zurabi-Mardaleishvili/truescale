# TrueScale AI

Paste a product link from an online store and see the product in AR at its real size.
`agent-service/` is the FastAPI + LangGraph backend, `frontend/` the Next.js site; `docs/plan.md` is the technical plan.

## Offline fallback

Recorded demo scans (plan section 10). Replay reads `demo/recordings/*.json` and the result page loads the GLBs from `frontend/public/demo/`, so the demo needs no internet, Supabase or Claude.

**1. Record the demo URLs (online, the day before).** List them in `demo/urls.yaml`. With the backend running normally, in a second terminal:

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
uv run --env-file .env python ..\scripts\record_demo.py
```

This runs each URL through the real graph (Claude costs included). It writes `demo/recordings/<slug>.json`, upserts `demo_recordings`, and downloads `frontend/public/demo/<slug>.glb` (plus `<slug>.model.glb` when there is a 3D model).

**2. Build the frontend in offline mode (online: `next/font` downloads the fonts at build time).**

```powershell
cd C:\Users\User\Desktop\Projects\truescale\frontend
$env:NEXT_PUBLIC_OFFLINE = "1"
$env:NEXT_PUBLIC_API_URL = "http://127.0.0.1:8765"
pnpm build
Remove-Item Env:NEXT_PUBLIC_OFFLINE, Env:NEXT_PUBLIC_API_URL
```

**3. On stage, without internet: the backend serving replays only (terminal 1).**

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
$env:DEMO_REPLAY_ONLY = "true"
$env:ALLOWED_ORIGINS = "http://localhost:3000"
uv run --offline --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8765 --loop asyncio:SelectorEventLoop
```

**4. The frontend (terminal 2).**

```powershell
cd C:\Users\User\Desktop\Projects\truescale\frontend
pnpm start
```

Open http://localhost:3000, enter the access code and paste a demo URL. Every request is a replay in this mode, and any other link gets "This server only replays the recorded demo links right now." Show the AR moment from the backup video. Rehearse once with Wi-Fi off. Close terminal 1 afterwards: the `$env:` values last only for that terminal.

**Replay mode, online.** On the normal backend, open the paste page with `?replay=1` (for example `https://truescale-flax.vercel.app/?replay=1`). Demo URLs then replay in that tab, and other links run the real graph. `?replay=0` turns it off.
