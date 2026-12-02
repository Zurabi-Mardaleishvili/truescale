# Troubleshooting

Common problems and what to do about them. All commands are Windows PowerShell.

## The backend won't start

| Symptom | Cause and fix |
|---|---|
| `Missing required environment variables: ... See agent-service/.env.example and start the backend with --env-file .env.` | Start it with `uv run --env-file .env ...` from `agent-service/`, and fill in the six required variables ([configuration.md](configuration.md)). |
| `<NAME> must be true or false.` / `must be a number.` / `must be a whole number.` / `must be at least 1.` / `must not be negative.` | Fix that variable in `.env`. |
| `ENABLE_AUTO_3D is on but HF_TOKEN is missing.` | Add `HF_TOKEN`, or set `ENABLE_AUTO_3D=false`. |
| `LANGSMITH_TRACING is on but LANGSMITH_API_KEY is missing.` | Add the key, or set `LANGSMITH_TRACING=false`. |
| An error about psycopg and the `ProactorEventLoop` | The `--loop asyncio:SelectorEventLoop` flag is missing. Async psycopg can't run on Windows' default loop. Use the exact command from [deployment.md](deployment.md). |
| Can't connect to the database at startup | Check that `DATABASE_URL` is Supabase's **session pooler** string, and that the Supabase project isn't paused. |
| A changed `.env` value has no effect | Restart the backend. `--reload` watches code only. |
| `Model prices in app/config.py need checking` in the log | `PRICES_CONFIRMED` is `False`: check the prices against OpenAI's pages ([configuration.md](configuration.md#model-prices)). This is a warning, not an error. |

## The site can't reach the backend

| Symptom | Cause and fix |
|---|---|
| "Can't reach the TrueScale server. Check your connection and try again." | The backend or the tunnel is down. Run both health checks below. |
| A CORS error in the browser console | The site's origin isn't in `ALLOWED_ORIGINS`. Add `https://truescale-flax.vercel.app` (or `http://localhost:3000`), then restart. |
| The response is an ngrok HTML page instead of JSON | The `ngrok-skip-browser-warning` header is missing. Call the backend only through `frontend/lib/api.ts`, which always sends it. With `curl.exe`, add `-H "ngrok-skip-browser-warning: true"`. |
| Local frontend is slow or fails to connect to `localhost:8765` | Use `http://127.0.0.1:8765`. The backend listens on IPv4 `127.0.0.1` only, and `localhost` may resolve to IPv6 first. |
| The deployed site still calls an old backend URL | `NEXT_PUBLIC_API_URL` is baked in at build time: change it on Vercel and redeploy. |

Health checks:

```powershell
curl.exe -m 5 http://127.0.0.1:8765/health
curl.exe -m 10 -H "ngrok-skip-browser-warning: true" https://quotation-labrador-scolding.ngrok-free.dev/health
```

Both should print `{"ok":true}`. In PowerShell, `curl` is an alias for `Invoke-WebRequest`; always type `curl.exe`.

If the local check passes and the public one fails, ngrok isn't running or points elsewhere:

```powershell
ngrok http --url=quotation-labrador-scolding.ngrok-free.dev 127.0.0.1:8765
```

## Errors in the browser

| Message | Meaning |
|---|---|
| "That access code didn't work. Enter it again." | 403: the code is wrong or missing. The stored code is cleared, and the form asks again. |
| "Too many requests from this network. Wait a minute and try again." | 429: a rate limit ([cost-and-safety.md](cost-and-safety.md#access-code-and-rate-limits)). A whole venue behind one public IP shares it. |
| "Paste a full product link starting with https://." | The URL isn't a plain http(s) link with a host. |
| "This scan isn't waiting for confirmation." | 409: the scan was already confirmed, failed, or is still running (e.g. a confirm sent twice). Reload the scan page. |
| "No scan with this id." | 404: wrong id, or the scan was deleted. |
| "Something went wrong with this scan. Try again, or enter the dimensions yourself." | The run raised an error. The details are in the backend's terminal, not in the browser. |
| "This server only replays the recorded demo links right now." | The backend runs with `DEMO_REPLAY_ONLY=true` and the link has no recording ([demo.md](demo.md)). |

## A scan gives no size, or a wrong one

| Trace says | Cause and fix |
|---|---|
| `<store> answered HTTP 429 (rate limited). You can enter the dimensions yourself.` | The store is blocking us. A 429 is never retried. For **isurve.ge** this happens after one request, so don't scan it repeatedly. Use saved fixtures and replay mode ([evaluation.md](evaluation.md#isurvege)). |
| `... answered HTTP 403 ...`, then a browser attempt | Bot protection. Chromium tries once (if `ENABLE_BROWSER`); if that fails too, the user enters the size. |
| `The browser couldn't load the page (...)` | Chromium isn't installed, or the page timed out (35 s). Run `uv run playwright install chromium` from `agent-service/`. |
| `Today's AI budget is used up: ...` | `DAILY_BUDGET_USD` is reached for this UTC day, so the scan uses only the parsers. Raise the budget in `.env` and restart, or wait for the next UTC day. |
| `Couldn't check today's AI budget: ...` | The database couldn't be reached for the check, so AI is off for this scan (fail closed). Check the database connection. |
| `Stopped: this scan's cost limit was reached` | `MAX_SCAN_USD` was hit. The user enters the missing sides. |
| `No category norms yet: size plausibility not checked` | `category_norms` is empty. Run `seed_norms.py --insert` and restart ([scripts.md](scripts.md#seed_normspy)). |
| A packed or flat-pack size was proposed | The confirm form warns about it. The user can correct it. If it repeats on one store, save a fixture and add the store's wording to the parser's packed words, with a test. |
| A reused size ("This size was confirmed for … on …") looks wrong | Use **Measure again** on the confirm form (a rescan ignores confirmed results). |

A scan left running when the backend stopped is marked **failed** at the next startup, after 10 minutes without activity. Paste the link again.

## The 3D model

The result page shows "3D model unavailable: \<reason\>". The Fit Box is still the result. All reasons are listed in [3d-models.md](3d-models.md#failure-reasons-users-see). The common ones:

| Reason | Fix |
|---|---|
| Hugging Face GPU quota used up for today | Wait for the daily ZeroGPU reset. A second scan of the same product reuses the existing model and needs no quota. |
| 3D service unavailable / busy | The Space is asleep, building or busy. Try again later. |
| 3D service rejected the Hugging Face token | Check `HF_TOKEN` and restart the backend. |
| no product photo large enough for a 3D model | The store's photos are under 512 px on their shorter side. Nothing to fix. |
| the server restarted before the 3D model was ready | The backend restarted (e.g. `--reload`) during the job. Don't use `--reload` in demos. |

No 3D model status at all means `ENABLE_AUTO_3D` was off when the scan was confirmed.

## Tests

| Symptom | Cause and fix |
|---|---|
| `test_db_integration.py` is skipped | `DATABASE_URL` isn't set. Run `uv run --env-file .env pytest tests/test_db_integration.py`. |
| `test_browser_render.py` fails to launch Chromium | Run `uv run playwright install chromium`. |
| `test_fixtures.py` fails after a parser change | The change altered what a fixture's parsers find. If that's intended, refresh the snapshot with `save_fixture.py <name> <url> --offline`; otherwise it's a regression. |
| `pnpm lint` or `pnpm build` complains about a Next.js API | Next.js 16.4 differs from older versions. Read the guide in `frontend/node_modules/next/dist/docs/` ([frontend/README.md](../frontend/README.md)). |

## Offline demo

| Symptom | Cause and fix |
|---|---|
| The offline result page shows no 3D object | `frontend/public/demo/<slug>.glb` is missing. `*.glb` is gitignored, so run `record_demo.py` on the presenting machine, then rebuild ([demo.md](demo.md#the-glb-files-are-not-in-git)). |
| The offline build fails on fonts | `next/font` downloads fonts at build time: build while online. |
| The offline backend tries to reach the internet | Check that `$env:DEMO_REPLAY_ONLY = "true"` was set **in the same terminal** before `uv run --offline ...`. |
