# frontend: the TrueScale website

A Next.js 16.4 app (App Router, `cacheComponents`), React 19 and Tailwind CSS 4. It lets you paste a product link, watch the scan live, confirm the size, and see the Fit Box in 3D and AR. It is deployed on Vercel at `https://truescale-flax.vercel.app` ([../docs/deployment.md](../docs/deployment.md)).

> **Next.js 16.4 has breaking changes.** APIs, conventions and file structure may differ from what you know. Before writing code, read the relevant guide in `node_modules/next/dist/docs/` and heed deprecation notices (see [AGENTS.md](AGENTS.md)). Components that fetch uncached data go inside `<Suspense>`.

## Setup and commands (Windows PowerShell)

```powershell
cd C:\Users\User\Desktop\Projects\truescale\frontend
pnpm install
pnpm dev       # http://localhost:3000
pnpm lint      # ESLint (next core-web-vitals + typescript rules)
pnpm test      # vitest: lib/*.test.ts
pnpm build     # production build
pnpm start     # serve the production build
```

The backend must be running for scans to work ([../agent-service/README.md](../agent-service/README.md)). Its `ALLOWED_ORIGINS` must include the frontend's origin (`http://localhost:3000` by default).

## Environment variables

Both are read at **build time** (they are inlined into the browser bundle). Locally, put them in `frontend/.env.local`; on Vercel, in the project's environment variables.

| Variable | Default | What it does |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | `http://127.0.0.1:8765` | The backend's base URL. See the values below. |
| `NEXT_PUBLIC_OFFLINE` | unset | `1` builds the offline demo: the result page of a replayed scan loads its GLBs from `/demo/<slug>.glb` instead of Supabase Storage ([../docs/demo.md](../docs/demo.md)). |

`NEXT_PUBLIC_API_URL` values:

| Where | Value |
|---|---|
| Local (`pnpm dev`) | Leave it unset, or `http://127.0.0.1:8765` (not `localhost`). |
| Vercel (production) | `https://56-228-100-236.sslip.io`, the backend on AWS. Type **Config** (a `NEXT_PUBLIC_` variable can't be a Secret), for Production and Preview. |
| Vercel, ngrok fallback | `https://quotation-labrador-scolding.ngrok-free.dev`, a local backend behind ngrok. |

A change on Vercel needs a redeploy, because the value is built into the bundle ([../docs/deployment.md](../docs/deployment.md#frontend-vercel)).

Anything named `NEXT_PUBLIC_*` is public. Never put `OPENAI_API_KEY`, `DATABASE_URL`, `SUPABASE_SECRET_KEY` or any other backend secret in a frontend variable.

## Pages

| Route | File | What it shows |
|---|---|---|
| `/` | `app/page.tsx` | The paste form (`PasteForm`) and three steps explaining the app. |
| `/scan/[id]` | `app/scan/[id]/page.tsx` | `ScanFlow`: the live trace, then the confirm form, then a redirect to the result. |
| `/r/[id]` | `app/r/[id]/page.tsx` | `ResultView`: the Fit Box (or 3D model) in 3D and AR, its size, the evidence and a QR code, so the page opens on a phone. |
| errors | `app/error.tsx`, `app/not-found.tsx` | A message with "Try again" and a link home. |

The scan and result pages read their `id` inside `<Suspense>`: the heading is the static shell, and the rest streams in. The result page fetches the scan in the browser, not on the server, because `GET /scans/{id}` is rate-limited per network and server-side fetches would all share Vercel's.

## How a scan moves through the pages

1. `PasteForm` adds `https://` if it's missing and calls `startScan` (`lib/live-scan.ts`). That opens `POST /scans` and resolves as soon as the first line names the scan id. The page then navigates to `/scan/<id>`.
2. `startScan` keeps reading the stream in the background and buffers every line. `ScanFlow` follows that buffer: buffered events first, then live ones. After a reload the buffer is gone, so `ScanFlow` polls `GET /scans/{id}` every 2 s instead (the backend finishes the run either way).
3. When the `awaiting_confirmation` line arrives, `ConfirmForm` shows the size in centimetres. The user can edit it, switch between box and cylinder, or pick one of the page's size options. When nothing usable was found, the form offers the sources the checker couldn't confirm, so the user can tap one to fill the form. When the size is a reused confirmed result, the form offers a rescan, which measures again from scratch.
4. Confirming posts to `/scans/{id}/confirm` and reads that stream until `done`, then goes to `result_path` (`/r/<id>`).
5. `ResultView` polls `GET /scans/{id}`: every 2 s while the scan is still running, every 5 s while the 3D model is `queued` or `generating`, and not at all after that (`lib/model-status.ts`).

## Components

| Component | Role |
|---|---|
| `PasteForm` | The link input; starts a scan. |
| `ScanFlow` | The scan page's state machine (running, awaiting, confirming, done, failed). Merges trace events by `seq`, so duplicates from replays and polling are harmless. |
| `TracePanel` | The live trace grouped into steps by graph node, with elapsed time and AI cost. |
| `ConfirmForm` | The proposed size, confidence badge, packed-size warnings, size options and sources to check; inputs in cm. |
| `EvidencePanel` | Where every number came from: the values used first, the rest folded away; also `ProductPhotos`. |
| `ConfidenceBadge` | High, medium or low (thresholds 0.85 and 0.60, the same as the backend). |
| `ResultView` | The result page: viewer, Fit Box / 3D model toggle, 3D model status line, evidence, QR code. |
| `ModelViewer`, `ModelViewerElement` | `<model-viewer>`, loaded only in the browser. AR uses `ar-modes="webxr scene-viewer quick-look"`, `ar-scale="fixed"` (no pinching to the wrong size) and `ar-placement="floor"`. The "View in your room" button only appears where AR can start. |
| `QrCode` | A QR code of the current page, for opening it on a phone. |
| `Notice` | Error and warning boxes with retry and home actions. |
| `Icons` | Small inline SVG icons. |

`types/model-viewer.d.ts` gives JSX types for the `<model-viewer>` element.

## lib/

| File | Role |
|---|---|
| `api.ts` | **The only way to call the backend** (see below). |
| `stream.ts` | `postStream`: POST JSON and read the NDJSON response line by line. `EventSource` can't POST or send headers, so this uses `fetch` and a stream reader. |
| `live-scan.ts` | Hands a running `POST /scans` stream from the paste page to the scan page; remembers the pasted link per scan (for rescans). |
| `scans.ts` | `fetchScan` and the `useScanPolling` hook (stops on 404, waits 15 s after a 429). |
| `model-status.ts` | Poll intervals and the 3D model status line. |
| `trace.ts` | Groups trace events into steps; formats durations, costs and links in summaries. |
| `units.ts` | Millimetres ⇄ centimetres for the form (the backend stores mm; people type cm). Maximum 5000 cm, the backend's 50 m limit. |
| `demo.ts` | Replay mode and the offline build. |
| `types.ts` | TypeScript shapes of the backend's API. |

### lib/api.ts: the only way to call the backend

Every request goes through `apiFetch(path, init)`. It:

- prefixes `NEXT_PUBLIC_API_URL`;
- always sends `ngrok-skip-browser-warning: true`, so ngrok's free plan doesn't answer with its HTML warning page. Production runs behind Caddy, which passes the header through, and the backend ignores it. It stays so that switching to the ngrok fallback is only a change of `NEXT_PUBLIC_API_URL`;
- sends `x-demo-replay: 1` while replay mode is on.

`errorFrom(response)` turns a failed response into a user-facing message. Don't call `fetch` on the backend anywhere else.

## Replay mode and the offline build

- **Replay mode (online).** Open the home page with `?replay=1`. The flag is stored in `sessionStorage` for that tab and removed from the address bar. While it's on, every request carries `x-demo-replay: 1`, and the backend streams the recording of a demo URL with its original timing instead of running the graph. `?replay=0` turns it off.
- **Offline build.** Build with `NEXT_PUBLIC_OFFLINE=1` so the result page of a replayed scan (one whose view has a `demo_slug`) loads `/demo/<slug>.glb` and `/demo/<slug>.model.glb` from `public/demo/`. Those files are written by `scripts/record_demo.py`. `*.glb` is gitignored, so they exist only on the machine that recorded them.

Step-by-step instructions: [../docs/demo.md](../docs/demo.md).
