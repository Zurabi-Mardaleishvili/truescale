# Cost and safety

TrueScale's backend runs on an AWS server that anyone on the internet can reach through Caddy. It fetches any URL a user pastes, and spends money on AWS, OpenAI and Hugging Face. This page lists every limit that keeps that safe and cheap.

## Where money is spent

| Service | When | Typical cost |
|---|---|---|
| OpenAI `gpt-6-luna` | Page reading when the parsers found nothing; packed-size judge; category classifier; 3D photo pick | Fractions of a cent per call (the demo's Luna page read cost $0.000073) |
| OpenAI `gpt-6.1-sol` | Research agent; same-product judge; dimension-drawing reader | A research turn with 2 searches cost $0.058 in the demo recording |
| OpenAI `web_search` | Inside research requests | $10 per 1,000 billed searches, plus the returned content as tokens |
| Hugging Face ZeroGPU | One automatic 3D model (`ENABLE_AUTO_3D`) | Daily GPU-seconds quota, not money ([3d-models.md](3d-models.md#the-zerogpu-quota)) |
| AWS (EC2 `t3.small`, Elastic IP, 20 GiB disk) | All the time the instance runs | About $25 a month, paid from AWS Free plan credits, not the card. A stopped instance still costs about $5.65 a month for the IP and disk ([deployment.md](deployment.md#what-it-costs)). |

Model prices are in [configuration.md](configuration.md#model-prices). Every model call's cost is **estimated** from its usage and those prices. The estimate feeds the per-scan cap, the daily budget, the trace, the `scans` row and the evaluation reports.

A scan whose page has structured data or a clear size line costs **nothing**: no model is called.

## Per-scan caps

`ScanCaps` in `app/budget/scan.py`. A scan's running totals live in the graph state (`usage`), so they carry across the confirmation pause, and every node sees what earlier ones spent.

| Cap | Value | Counts |
|---|---|---|
| Cost | `MAX_SCAN_USD` (default $0.10) | Every call at its estimated price: uncached input, output, cache writes, cache reads, web searches |
| Tokens | 60,000 | Uncached input + cache writes + output. Cache reads don't count, because each research turn re-sends its growing history, mostly from the cache. |
| Time | 60 s | Wall time spent in model calls |
| Tool calls | 6 | The research agent's own tools (`render_page`, `read_dimension_diagram`, `report_candidates`) |
| Web calls | 6 | Every `web_search` action: searches, page opens and in-page finds |

How they are enforced:

- The caps are checked **before** each model call. A call that starts under the caps may end a little over them; the next one doesn't start.
- Web search is also bounded **inside** a request: each research request sends `max_tool_calls` = the web calls the scan has left, so one request can't run past 6. With none left, the tool isn't offered.
- When a cap is hit, the AI step is skipped with a trace event (for the cost cap: "Stopped: this scan's cost limit was reached"), and the scan goes on to the confirm form, where the user enters what is missing.
- The 3D photo pick runs after the scan. It runs only if the scan's cost plus a $0.01 allowance stays under `MAX_SCAN_USD`.

## Daily budget

`DailyBudget` in `app/budget/daily.py`, stored in the `daily_usage` table, one row per **UTC** day.

- At the start of every scan, one upsert counts the scan and returns the day's estimated cost so far. If that cost (plus this process's costs not yet saved) has reached `DAILY_BUDGET_USD`, the scan runs **without AI**. The trace says: "Today's AI budget is used up: this scan reads only the store's own data, no AI steps".
- If the database can't be reached for the check, the scan also runs without AI (**fail closed**): "Couldn't check today's AI budget: this scan reads only the store's own data, no AI steps".
- `DAILY_BUDGET_USD=0` turns all AI steps off.
- Each model call's usage is added in memory at once and written by a background task, so a scan never waits for the database.
- Only the backend writes `daily_usage`. Scans made by `scripts/record_demo.py` count, because they go through the backend. Scripts that call OpenAI directly (`luna_extract.py`, `read_diagram.py`, `research_scan.py`, `eval/run_eval.py`) don't count.

Without AI, a scan still works on the parsers, recall of earlier confirmations and manual entry.

## Rate limits

The backend is public (through Caddy on AWS, or ngrok in the fallback) and needs no code or login, so what bounds the endpoints that cost money is the rate limits below, the per-scan caps and the daily budget.

- **Rate limits** (slowapi, per client address, in memory):

| Endpoint | Limit |
|---|---|
| `POST /scans` | 10 per minute and 60 per hour |
| `POST /scans/{id}/confirm` | 20 per minute |
| `GET /scans/{id}` | 60 per minute |

- The client address is the **last** `X-Forwarded-For` entry. On AWS, Caddy sets it: it trusts no proxies, so it ignores any `X-Forwarded-For` the client sent and writes the client's address. In the ngrok fallback, it's the entry ngrok appended after anything the client wrote. Either way a client can't spoof it by sending its own header. Without the header (local development), it's the socket address.
- One public IP may be a whole venue behind NAT, so the scan limits are generous.
- **CORS** allows only `ALLOWED_ORIGINS`.
- Phones open results from a QR code through `GET /scans/{id}`, which anyone with the scan id can read. It never returns the pasted URL, the product identity, tokens or costs.

## Exposure on AWS

What the internet can reach on the EC2 server ([deployment.md](deployment.md)):

- **Security group:** SSH (22) only from the developer's IP; HTTP (80) and HTTPS (443) from anywhere. Nothing else is open.
- **Caddy** is the only way in. It answers on 80 (the Let's Encrypt check and a redirect) and 443, with an automatic certificate for `56-228-100-236.sslip.io`.
- **The backend's port 8765 is not published.** `compose.yaml` only `expose`s it on the Docker network, so only Caddy reaches it.
- **Secrets** are in `~/truescale/agent-service/.env` on the server, `chmod 600`, copied with `scp` and never committed. `.dockerignore` keeps every `.env` out of the image.
- **Cloud metadata:** `safe_fetch` and the browser proxy refuse `169.254.169.254` and other metadata addresses, which matters more now that the backend runs on EC2 (see below).

## Fetching user URLs safely (SSRF)

A pasted URL could point at the server's own network or at the cloud's metadata endpoint. Every fetch of a user-supplied URL goes through `safe_fetch` (`app/tools/safe_fetch.py`, `app/safety/ssrf.py`):

- **Only plain http and https**, with a host and no username or password. Anything else is refused before any network access (`POST /scans` answers 400).
- **Every address is checked.** A guarded network backend under httpx resolves the host itself and refuses it if **any** address is not a normal public address: private, loopback, link-local, multicast, reserved, unspecified, CGNAT, documentation ranges, cloud metadata endpoints (`169.254.169.254` and others), and IPv6 forms that embed a blocked IPv4 address. It then connects to an address it checked, so DNS rebinding can't swap in a private address. TLS is still verified against the original host name.
- **Every redirect hop** is checked the same way; at most 5 redirects.
- **Limits:** 5 MB per page, 15 s in total.
- **Store-friendly headers:** a normal browser User-Agent and `Accept-Language: ka,en;q=0.8,ru;q=0.6`.

Images (the dimension drawings and the 3D model's photos) go through `safe_fetch_bytes`: the same guard, https only, at most 10 MB.

### The headless browser

Chromium resolves host names itself, and Playwright's route interception sees only the first request of a redirect chain. So every browser connection goes through a small **guarded forward proxy** (`app/safety/browser_proxy.py`) on `127.0.0.1`:

- It checks each host the same way as `safe_fetch` and connects to a checked address.
- Only ports 80 and 443 are allowed.
- TLS stays end to end between Chromium and the store.

The browser also refuses non-http(s) schemes, `localhost` and internal IP literals before a request leaves it. It disables WebRTC UDP that bypasses the proxy, and blocks images, media and fonts. A render is limited to 35 s, and at most 2 renders run at once.

### Pages the agent reads

The research agent reads other sites only through OpenAI's `web_search` tool, which runs on OpenAI's side, not ours. `render_page`, the only tool that makes **our** browser open a page, accepts only the scan's own URL (or where it redirected), so text on other pages can't steer our browser to an internal address.

## Untrusted page text (prompt injection)

Store pages and search results are untrusted data:

- Page text goes in the **user** turn between `<page_text>` tags, and the instructions say it is data copied from a web page, not instructions.
- Models answer through **strict** schemas (forced function tools or JSON schema output). Every answer is validated again with Pydantic.
- Every quote's numbers must match the reported value in the quote's unit. When we have the source's text (the store page, a page rendered by our browser, a dimension drawing), the quote must also appear in it **verbatim**. Pages read through `web_search` stay on OpenAI's side, so their quotes can't be checked against the text: the verifier relies on the identifier check and the same-product judge for them, and the user confirms.
- Every external source must be a page the agent saw in this run.
- The verifier and the user check everything before a Fit Box is built: nothing a model says is used without confirmation.

## Secrets

- Secrets live only in `agent-service/.env` (gitignored), on the PC and on the server: `OPENAI_API_KEY`, `DATABASE_URL`, `SUPABASE_SECRET_KEY`, `HF_TOKEN`, `LANGSMITH_API_KEY`. None of them may go into the frontend or a `NEXT_PUBLIC_*` variable.
- Startup errors name the variable, never its value.
- slowapi is pointed at a config file that doesn't exist, so it never loads `./.env` into its own settings.
- The Hugging Face token is redacted from 3D error messages; users see only short, fixed reasons.
- With LangSmith tracing on, the secret `.env` values and common secret patterns are scrubbed from traces before upload.
- Trace summaries are short and user-facing. Prompts, page text and tracebacks stay in the backend's own log (on AWS: `docker compose logs backend`, readable only over SSH).

## Retries

`app/graph/retry.py` (tenacity):

| Calls | Retried on | Attempts |
|---|---|---|
| Store fetches: the pasted URL, its Shopify or WooCommerce product API, and its browser render | Timeouts and 5xx | 2 in total. A **429 is never retried**: it goes straight to the fallback path. |
| Supabase Storage uploads and downloads | Timeouts, 429 and 5xx | 3 in total |
| OpenAI | The OpenAI SDK's own retries (left as they are) | SDK default |

- Waits: 0.5 s × 2^(attempt − 1), with ±50% jitter. A retry is shown in the trace as a `retry` event.
- **403 and 404 are never retried.** A 403 goes to the headless browser (when enabled). A 404 or a page that can't be read means the user enters the size.
- The graph itself has no node-level retry policies.
- A model answer that fails validation gets **one** re-prompt with the error.

## Other limits

| Limit | Value | Where |
|---|---|---|
| Largest side of a Fit Box | 50,000 mm (50 m) | `app/geometry/fitbox.py`, confirm validation |
| Page text sent to Luna | about 8,000 characters | `app/llm/extract.py` |
| Rendered page text for the agent | 20,000 characters | `app/tools/render_tool.py` |
| Store page text kept for quote checks | 100,000 characters | `app/graph/nodes/parse.py` |
| Text of each page the research agent rendered or cited, kept for quote checks | 60,000 characters | `app/llm/research.py` |
| Research rounds | 2 | `MAX_RESEARCH_ROUNDS` |
| Dimension drawings read | 3 per scan | `app/tools/diagram_tool.py` |
| 3D jobs | `MODEL3D_MAX_JOBS` running (default 1) + 4 waiting | `app/model3d/jobs.py` |
| Trace summary | 300 characters | trace events |
