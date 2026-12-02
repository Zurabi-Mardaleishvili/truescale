# Deployment

TrueScale runs in three places:

- **The frontend** is on Vercel.
- **The backend** runs on the developer's Windows machine and is exposed to the internet through an ngrok static domain.
- **Data and 3D files** are in Supabase.

```mermaid
flowchart LR
    Phone[Phone / laptop browser] -->|https| Vercel["Vercel<br/>truescale-flax.vercel.app"]
    Phone -->|"API calls (https)"| Ngrok["ngrok<br/>quotation-labrador-scolding.ngrok-free.dev"]
    Ngrok --> Backend["Backend<br/>127.0.0.1:8765"]
    Backend --> Supabase[(Supabase Postgres + Storage)]
    Phone -->|GLB downloads| Storage["Supabase Storage<br/>(public buckets)"]
```

The browser loads the site from Vercel and calls the backend **directly** through ngrok. Vercel doesn't proxy API calls. 3D files come straight from Supabase Storage, not through the tunnel.

## Backend (local, behind ngrok)

The backend listens on `127.0.0.1:8765` only. Nothing else on the network can reach it except through ngrok.

**Terminal 1: the backend.** For Demo Day and rehearsals, run it without `--reload`:

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
uv run --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8765 --loop asyncio:SelectorEventLoop
```

During development, add `--reload`. Don't use it for demos: a reload restarts the process, and running scans and 3D jobs die with it.

- **Always pass `--loop asyncio:SelectorEventLoop`.** Async psycopg can't run on Windows' default Proactor event loop. Playwright needs a Proactor loop, so it runs on its own loop in a separate thread (`browser_loop.run(...)` in `app/tools/browser.py`).
- Restart after any `.env` change.
- `ALLOWED_ORIGINS` must include `https://truescale-flax.vercel.app` for the deployed site (and `http://localhost:3000` for local development), comma-separated.

**Terminal 2: the tunnel**, only while the public site or a phone needs the backend:

```powershell
ngrok http --url=quotation-labrador-scolding.ngrok-free.dev 127.0.0.1:8765
```

Stop it (Ctrl+C) when you're done. The backend is then reachable only from this machine.

**Health checks.** Both print `{"ok":true}`:

```powershell
curl.exe -m 5 http://127.0.0.1:8765/health
curl.exe -m 10 -H "ngrok-skip-browser-warning: true" https://quotation-labrador-scolding.ngrok-free.dev/health
```

Use `curl.exe`, not `curl`: in Windows PowerShell, `curl` is an alias for `Invoke-WebRequest`.

**About ngrok's free plan.** Without the `ngrok-skip-browser-warning` header, ngrok may answer a browser with an HTML warning page instead of the backend's JSON. `frontend/lib/api.ts` sends the header on every request.

### Dockerfile

`agent-service/Dockerfile` (and the `requirements.txt` it installs) isn't used in the current setup: the backend runs locally behind ngrok.

## Frontend (Vercel)

- Vercel project `truescale`, framework Next.js, production domain `https://truescale-flax.vercel.app`.
- The app is in `frontend/`. The project's Root Directory setting should be `frontend` (to confirm in the Vercel dashboard).
- There is no `vercel.json`. The build is Vercel's default for Next.js, using pnpm (`frontend/pnpm-lock.yaml`).

Environment variables on Vercel (Project → Settings → Environment Variables):

| Variable | Value |
|---|---|
| `NEXT_PUBLIC_API_URL` | `https://quotation-labrador-scolding.ngrok-free.dev` |

They are inlined at **build time**, so redeploy after changing one. They are public: never put a backend secret in a Vercel variable ([configuration.md](configuration.md#frontend-variables)). Don't set `NEXT_PUBLIC_OFFLINE` on Vercel; it's only for the local offline build.

The project has Vercel's Deployment Protection on (Standard Protection), so preview deployment URLs ask for a Vercel login. Share the production domain, and check it once in a private window to make sure visitors aren't asked to log in.

## Supabase

- Project `nrofqbibwkpirwrihwyo`, region Singapore (ap-southeast-1).
- Apply `agent-service/sql/schema.sql` in the SQL editor ([database.md](database.md#applying-the-schema)).
- Create the public Storage buckets `fitboxes` and `models`.
- Use the **session pooler** connection string as `DATABASE_URL`.
- Seed the category norms with `scripts/seed_norms.py --insert` ([scripts.md](scripts.md#seed_normspy)).

## Checklist for a public session

1. The backend runs without `--reload`, and `/health` answers locally.
2. ngrok runs, and `/health` answers through the tunnel.
3. `ALLOWED_ORIGINS` includes the Vercel domain.
4. The Vercel deployment's `NEXT_PUBLIC_API_URL` is the ngrok domain.
5. `scripts\preflight.ps1` passes ([demo.md](demo.md#pre-flight-checks)).
6. Afterwards: stop ngrok.
