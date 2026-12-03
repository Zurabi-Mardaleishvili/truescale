# Deployment

TrueScale runs in four places:

- **The frontend** is on Vercel.
- **The backend** runs on one AWS EC2 server in Singapore, in Docker. Caddy, in a second container, gives it HTTPS.
- **Data and 3D files** are in Supabase, also in Singapore.
- **AI** runs on OpenAI (Luna, Sol, web search) and a Hugging Face Space (TRELLIS.2).

```mermaid
flowchart LR
    User["Browser or phone"] -->|loads the site| Vercel["Vercel<br/>truescale-flax.vercel.app"]
    User -->|"API calls (https)"| Caddy
    subgraph EC2["AWS EC2 t3.small, Singapore (Docker)"]
        Caddy["caddy<br/>HTTPS, ports 80 and 443"] -->|"backend:8765"| Backend["backend<br/>FastAPI + LangGraph, Chromium"]
    end
    Backend --> Supabase[("Supabase<br/>Postgres + Storage")]
    Backend --> OpenAI["OpenAI<br/>Luna, Sol, web search"]
    Backend --> HF["Hugging Face<br/>TRELLIS.2"]
    User -->|"GLB files, straight from Storage"| Supabase
```

The browser loads the site from Vercel and calls the backend **directly** at `https://56-228-100-236.sslip.io`. Vercel doesn't proxy API calls. 3D files come straight from Supabase Storage, not through the backend.

Only ports 80 and 443 are open to the internet, and only Caddy can reach the backend.

## Current deployment

| What | Value |
|---|---|
| Server | EC2 `t3.small` (2 vCPU, 2 GiB RAM), Ubuntu 24.04, region Singapore (`ap-southeast-1`) |
| Account | AWS Free plan, paid from credits (about $25 a month, see [What it costs](#what-it-costs)) |
| Elastic IP | `56.228.100.236` |
| Backend address | `https://56-228-100-236.sslip.io` |
| Health check | `https://56-228-100-236.sslip.io/health` → `{"ok":true}` |
| Frontend | `https://truescale-flax.vercel.app` |
| Vercel variable | `NEXT_PUBLIC_API_URL=https://56-228-100-236.sslip.io` (type Config, Production and Preview) |
| Code on the server | `~/truescale` (a git clone of this repository) |
| Secrets on the server | `~/truescale/agent-service/.env` (chmod 600, never committed) |
| SSH key on the PC | `C:\Users\User\.ssh\truescale.pem` |

Connect to the server from PowerShell on the PC:

```powershell
ssh -i $HOME\.ssh\truescale.pem ubuntu@56.228.100.236
```

**Where a command runs matters.** Commands in `powershell` blocks run on your PC. Commands in `bash` blocks run on the server, after `ssh`. On the server the prompt looks like `ubuntu@ip-...:~/truescale$`. If you see `PS C:\...>`, you're still on your PC.

## What runs on the server

`docker compose up -d --build`, run from `~/truescale`, starts the two services in [compose.yaml](../compose.yaml):

| Service | Built from | Ports | Notes |
|---|---|---|---|
| `backend` | [agent-service/Dockerfile](../agent-service/Dockerfile), with the repository root as build context | `8765`, **exposed** to the Docker network only (not published on the server) | Reads `agent-service/.env` (`env_file`). `init: true` reaps Chromium's child processes; `ipc: host` gives Chromium enough shared memory; `restart: unless-stopped`. |
| `caddy` | the `caddy:2` image | `80:80` and `443:443` | Reads the [Caddyfile](../Caddyfile). Gets a Let's Encrypt certificate for `56-228-100-236.sslip.io` by itself and keeps it in the `caddy_data` volume. Port 80 answers the certificate check and redirects to https. |

The Caddyfile proxies everything to `backend:8765` with `flush_interval -1`, so every line of the NDJSON scan trace reaches the browser at once.

The backend image:

- starts from `mcr.microsoft.com/playwright/python:v1.65.2-noble`, which ships Chromium. Its version must equal `playwright` in `agent-service/uv.lock` (1.65.2);
- installs the exact versions from `uv.lock` with `uv sync --frozen --no-dev --no-install-project` (there is no `requirements.txt`);
- copies `agent-service/app` to `/srv/agent-service/app` and `demo/recordings` to `/srv/demo/recordings`, the same layout as the repository, so replay mode finds the recordings;
- runs `uvicorn app.main:app --host 0.0.0.0 --port 8765`. Linux's default event loop works for both psycopg and Playwright, so the Windows-only `--loop` flag isn't needed. There is no `--reload`.

[.dockerignore](../.dockerignore) keeps every `.env`, `.venv`, `node_modules`, `.git`, `frontend`, `docs`, `eval`, `scripts` and `agent-service/tests` out of the image. Because `eval/` isn't in the image, `DEV_FIXTURES` must be `false` on the server.

## What it costs

On AWS's Free plan the card is not charged. EC2 is paid from the Free Tier credits instead: $100 at sign-up and up to $100 more for doing starter activities, valid for 6 months. This setup uses about $25 of credits a month, so the first $100 lasts about 4 months.

| Item | Choice | Price | Per month, from credits |
|---|---|---|---|
| Server | EC2 `t3.small` (2 vCPU, 2 GiB RAM) in Singapore | $0.0264 per hour | about $19.30 |
| Public IP address | 1 Elastic IP | $0.005 per hour | about $3.65 |
| Disk | 20 GiB gp3 | about $0.10 per GiB | about $2 |
| **Total** | | | **about $25** |

Why these choices:

- **`t3.small`, not `t3.micro`.** Chromium plus the Python backend doesn't fit well in 1 GiB. A `t3.micro` (about $9.60 a month) only works with `ENABLE_BROWSER=false`.
- **Singapore.** The Supabase database is there, and every scan makes many database calls. A server next to it keeps scans fast.
- **Both are on AWS's Free-tier-eligible list** for accounts created after July 15, 2025: `t3.micro`, `t3.small`, `t4g.micro`, `t4g.small` and a few larger types.

Prices: [EC2 Free Tier](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-free-tier-usage.html), [Free Tier FAQ](https://aws.amazon.com/free/faqs/), [t3.small in Singapore](https://www.doit.com/compute/spot/ap-southeast-1/t3.small), [public IPv4 pricing](https://aws.amazon.com/blogs/aws/new-aws-public-ipv4-address-charge-public-ip-insights/). The disk price is an estimate. OpenAI and Hugging Face costs are separate ([cost-and-safety.md](cost-and-safety.md)).

**Saving credits.** Stop the instance in the EC2 console when you don't need it: **Instance state** → **Stop**. The server's hourly price stops, but the Elastic IP and the disk still cost about $5.65 a month. When you start it again, the containers start by themselves (`restart: unless-stopped`) and the address stays the same.

Check **Billing and Cost Management** → **Credits** about once a week.

## Day-to-day

Connect first (PowerShell, on the PC):

```powershell
ssh -i $HOME\.ssh\truescale.pem ubuntu@56.228.100.236
```

Then run these on the server (bash), in `~/truescale`:

| Task | Command |
|---|---|
| See what's running | `docker compose ps` |
| Watch the backend's logs | `docker compose logs -f backend` |
| Watch Caddy's logs (HTTPS problems) | `docker compose logs -f caddy` |
| Deploy new code | `git pull && docker compose up -d --build` |
| Apply a `.env` change | `docker compose up -d --force-recreate backend` |
| Restart the backend (no `.env` change, e.g. after seeding norms) | `docker compose restart backend` |
| Check memory | `free -h` |
| Free disk space from old images | `docker image prune -f` |
| Stop the app | `docker compose down` |

Check it from the PC (PowerShell):

```powershell
curl.exe -m 10 https://56-228-100-236.sslip.io/health
```

It prints `{"ok":true}`. Use `curl.exe`, not `curl`: in Windows PowerShell, `curl` is an alias for `Invoke-WebRequest`.

### Redeploying new code

1. On the PC: commit and push to `main` (the branch the server's clone tracks).
2. On the server:

   ```bash
   cd ~/truescale
   git pull && docker compose up -d --build
   docker compose logs -f backend
   ```

3. Wait for `Application startup complete`, then press Ctrl+C. That stops the log view, not the backend.

A rebuild restarts the backend, so a scan or 3D job running at that moment is lost. Don't deploy during a demo.

If `git pull` complains that it would overwrite `Caddyfile`, the server's copy differs from git. Run `git stash`, `git pull`, `git stash pop`, and commit the real host name to the repository so it doesn't happen again.

### Changing the production .env

The production secrets are in `~/truescale/agent-service/.env` on the server only. To change a value, on the server:

```bash
cd ~/truescale
nano agent-service/.env          # save with Ctrl+O, Enter, Ctrl+X
docker compose up -d --force-recreate backend
```

A plain `docker compose restart` does **not** reload `.env`. Use `--force-recreate`.

If your SSH session drops (`client_loop: send disconnect: Connection reset`), the containers keep running. Reconnect with `ssh` before running more server commands.

## First-time setup

This is how the server was set up the first time. Repeat it only to rebuild from zero.

### Step 1: AWS account

1. Go to [aws.amazon.com/free](https://aws.amazon.com/free) and create an account. Choose the **Free plan**. AWS asks for a card to verify you, but the Free plan doesn't charge it.
2. Turn on MFA for the root user: account menu (top right) → **Security credentials** → **Assign MFA device**.
3. In the region menu (top right), pick **Asia Pacific (Singapore) ap-southeast-1**. Do every step below in this region.
4. Open **Billing and Cost Management** → **Credits**. Note the balance and the expiry date. The console also lists starter activities that earn extra credits. Launching an EC2 instance is one of them.

### Step 2: The deployment files

They are already in the repository: [agent-service/Dockerfile](../agent-service/Dockerfile), [.dockerignore](../.dockerignore), [compose.yaml](../compose.yaml) and the [Caddyfile](../Caddyfile) ([What runs on the server](#what-runs-on-the-server)). `agent-service/requirements.txt` was deleted: the old Dockerfile installed it, and it was out of date.

Make sure they are pushed to the branch the server will clone (`main`). If they never reach GitHub, the server's copy won't have them, and Step 5 fails: `ls` shows no `Caddyfile`, `grep` answers `Caddyfile: No such file or directory`, or `docker compose` answers `no configuration file provided`.

### Step 3: Launch the EC2 instance

In the AWS console (region Singapore), open **EC2** → **Launch instance** and fill in:

| Field | Value |
|---|---|
| Name | `truescale-backend` |
| Image (AMI) | **Ubuntu Server 24.04 LTS**, 64-bit (x86), marked "Free tier eligible" |
| Instance type | **`t3.small`** |
| Key pair | **Create new key pair** → name `truescale`, type RSA, format `.pem`. Save the downloaded file as `C:\Users\User\.ssh\truescale.pem`. |
| Network settings | Tick **Allow SSH traffic from: My IP**, **Allow HTTPS traffic from the internet** and **Allow HTTP traffic from the internet** |
| Storage | **20 GiB**, gp3. The default 8 GiB is too small for the Playwright image. |
| Advanced details → Credit specification | **Standard**. T3 defaults to "Unlimited", which can bill extra for long CPU bursts. |

Click **Launch instance**.

**Check the firewall rules right away.** In the first deployment the HTTP and HTTPS ticks didn't take effect, and that caused the longest problem. Go to **EC2** → **Instances** → `truescale-backend` → **Security** tab. Under **Inbound rules** (the security group) you must see all three:

| Type | Port | Source |
|---|---|---|
| SSH | 22 | your IP only (`x.x.x.x/32`) |
| HTTP | 80 | `0.0.0.0/0` |
| HTTPS | 443 | `0.0.0.0/0` |

If one is missing, click the security group's name (`sg-...`) on that tab → **Edit inbound rules** → **Add rule** → **Save rules**. Port 8765 is never opened.

**Give it a fixed IP address.** Without this, the address changes every time the instance stops.

1. **EC2** → **Elastic IPs** → **Allocate Elastic IP address** → **Allocate**.
2. Select the new address → **Actions** → **Associate Elastic IP address** → choose `truescale-backend` → **Associate**.
3. The address is `56.228.100.236`.

Use **this** address in every command, never an example address from a guide. An example IP can belong to someone else's server: SSH then connects but answers `Permission denied (publickey)`.

**The backend's host name.** [sslip.io](https://sslip.io) is a free DNS service: `56-228-100-236.sslip.io` always points to `56.228.100.236`. That gives a real host name for HTTPS without buying a domain. Check it from PowerShell:

```powershell
nslookup 56-228-100-236.sslip.io
```

**Connect over SSH from PowerShell.** The first command makes the key file private, which SSH requires. Run it once.

```powershell
icacls $HOME\.ssh\truescale.pem /inheritance:r /grant:r "$($env:USERNAME):(R)"
ssh -i $HOME\.ssh\truescale.pem ubuntu@56.228.100.236
```

Type `yes` the first time. From here on, `bash` commands run on the server.

If `ssh` **times out**, your home IP has probably changed since you created the SSH rule. Check it with `curl.exe -s https://checkip.amazonaws.com`, then set the SSH rule's source to **My IP** again.

### Step 4: Prepare the server

Add 2 GiB of swap (extra memory on disk) so a Chromium spike doesn't crash the backend. Then install Docker, Compose and git. On the server:

```bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2 git
sudo systemctl enable --now docker
sudo usermod -aG docker ubuntu
exit
```

`exit` logs you out so the new `docker` group takes effect. Connect again with the same `ssh` command, then check:

```bash
docker compose version
free -h
```

`free -h` should show about 1.9 GiB of memory and 2 GiB of swap.

### Step 5: Code, secrets, start

**1. Get the code.** On the server:

```bash
git clone https://github.com/YOUR-USER/YOUR-REPO.git ~/truescale
cd ~/truescale
ls
```

`ls` must show `agent-service`, `compose.yaml` and `Caddyfile`.

If the repository is private, git asks for a username and password. The username is your GitHub username. The password is a **fine-grained token**, not your GitHub password: GitHub → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**, with access to only this repository and **Contents** set to **Read-only**. Nothing appears on screen while you paste it; that's normal.

**2. Copy the secrets.** In a **second** PowerShell window on the PC:

```powershell
scp -i $HOME\.ssh\truescale.pem C:\Users\User\Desktop\Projects\truescale\agent-service\.env ubuntu@56.228.100.236:~/truescale/agent-service/.env
```

Back on the server, lock the file and edit it:

```bash
cd ~/truescale
chmod 600 agent-service/.env
nano agent-service/.env
```

Check these lines (the values to set, not secrets), then save:

```text
ALLOWED_ORIGINS=https://truescale-flax.vercel.app
DEV_FIXTURES=false
DEMO_REPLAY_ONLY=false
```

`DATABASE_URL` must be Supabase's **session pooler** URL, the same one used locally. Supabase's direct database address is IPv6-only, and this server has only IPv4. Every variable is described in [configuration.md](configuration.md).

**3. Check the host name in the Caddyfile:**

```bash
grep sslip Caddyfile
```

It prints `56-228-100-236.sslip.io {`. With a new Elastic IP, change the host name in the Caddyfile in the repository, push, and `git pull` on the server.

**4. Build and start.** The first build downloads about 2 GB and takes around 5 to 10 minutes:

```bash
docker compose up -d --build
docker compose logs -f backend
```

Wait for `Application startup complete`, then press Ctrl+C. The line `category_norms is empty: size plausibility isn't checked` is only a notice ([scripts.md](scripts.md#seed_normspy)).

**5. Check that Caddy got its certificate:**

```bash
docker compose logs --tail 20 caddy | grep -iE "obtained|error"
```

You want `certificate obtained successfully`. If you see `Timeout during connect (likely firewall problem)`, port 80 or 443 is closed: fix the inbound rules (Step 3), then run `docker compose restart caddy` so it tries again at once instead of waiting up to 10 minutes.

**6. Check it from the PC:**

```powershell
curl.exe -s https://56-228-100-236.sslip.io/health
```

You should see `{"ok":true}`. If it prints nothing, run it with `-v` instead of `-s` to see the error.

### Step 6: Point Vercel at the backend

See [Frontend (Vercel)](#frontend-vercel) below for the variable. Then test on `https://truescale-flax.vercel.app`:

- a **live** scan of the fridge link (not `?replay=1`): the trace lines should appear one by one, not all at the end;
- the desk link, to test the research agent and the headless browser;
- a replay scan with `?replay=1`;
- confirm a scan and wait for the 3D model.

## Frontend (Vercel)

- Vercel project `truescale`, framework Next.js, production domain `https://truescale-flax.vercel.app`.
- The app is in `frontend/`. The project's Root Directory setting should be `frontend` (to confirm in the Vercel dashboard).
- There is no `vercel.json`. The build is Vercel's default for Next.js, using pnpm (`frontend/pnpm-lock.yaml`).

Environment variables on Vercel (Project → Settings → Environments → Environment Variables):

| Variable | Value | Type | Environments |
|---|---|---|---|
| `NEXT_PUBLIC_API_URL` | `https://56-228-100-236.sslip.io` (no slash at the end) | Config | Production and Preview |

- `NEXT_PUBLIC_` variables are inlined at **build time**, so **redeploy** after changing one: **Deployments** → the latest one → **⋯** → **Redeploy**.
- They are public. A `NEXT_PUBLIC_` variable can't be the Secret type: Vercel refuses to save it ("Remove the public framework prefix to keep this value private"). Vercel can't turn an existing Secret into Config, so remove the variable and add it again as Config. Never put a backend secret in a Vercel variable ([configuration.md](configuration.md#frontend-variables)).
- Don't set `NEXT_PUBLIC_OFFLINE` on Vercel; it's only for the local offline build.
- Preview deployments get the same backend URL, but their origins aren't in the server's `ALLOWED_ORIGINS` (only the production domain is), so their API calls fail with a CORS error. Test on the production domain.

The project has Vercel's Deployment Protection on (Standard Protection), so preview deployment URLs ask for a Vercel login. Share the production domain, and check it once in a private window to make sure visitors aren't asked to log in.

## Supabase

- Project `nrofqbibwkpirwrihwyo`, region Singapore (ap-southeast-1).
- Apply `agent-service/sql/schema.sql` in the SQL editor ([database.md](database.md#applying-the-schema)).
- Create the public Storage buckets `fitboxes` and `models`.
- Use the **session pooler** connection string as `DATABASE_URL`, locally and on the server.
- Seed the category norms with `scripts/seed_norms.py --insert` from the PC ([scripts.md](scripts.md#seed_normspy)), then restart the backend on the server (`docker compose restart backend`), because it reads the norms once at startup.

## Local development

Development is unchanged and runs on the PC. The backend listens on `127.0.0.1:8765` only. In PowerShell:

```powershell
cd C:\Users\User\Desktop\Projects\truescale\agent-service
# Development: restarts when code changes
uv run --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8765 --loop asyncio:SelectorEventLoop --reload
# Without --reload (rehearsals, recording demos, the ngrok fallback)
uv run --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8765 --loop asyncio:SelectorEventLoop
```

- **Always pass `--loop asyncio:SelectorEventLoop` on Windows.** Async psycopg can't run on Windows' default Proactor event loop. Playwright needs a Proactor loop, so it runs on its own loop in a separate thread (`browser_loop.run(...)` in `app/tools/browser.py`).
- Restart after any `.env` change. `--reload` watches code only.
- Don't use `--reload` for demos: a reload restarts the process, and running scans and 3D jobs die with it.
- The local `.env` needs `http://localhost:3000` in `ALLOWED_ORIGINS` for `pnpm dev`.
- The local frontend talks to `http://127.0.0.1:8765` (the default of `NEXT_PUBLIC_API_URL`). Use `127.0.0.1`, not `localhost`.

```powershell
curl.exe -m 5 http://127.0.0.1:8765/health
```

## Fallback: ngrok

If the AWS server can't be used, the old setup still works: the backend on the PC, made public through the ngrok static domain `quotation-labrador-scolding.ngrok-free.dev`.

1. In Vercel, set `NEXT_PUBLIC_API_URL` to `https://quotation-labrador-scolding.ngrok-free.dev` and redeploy.
2. On the PC, check that the local `.env`'s `ALLOWED_ORIGINS` includes `https://truescale-flax.vercel.app`, then start the backend **without** `--reload` ([Local development](#local-development)).
3. In a second PowerShell window, start the tunnel:

   ```powershell
   ngrok http --url=quotation-labrador-scolding.ngrok-free.dev 127.0.0.1:8765
   ```

4. Check it:

   ```powershell
   curl.exe -m 10 -H "ngrok-skip-browser-warning: true" https://quotation-labrador-scolding.ngrok-free.dev/health
   ```

Stop the tunnel (Ctrl+C) when you're done, and set `NEXT_PUBLIC_API_URL` back to the AWS address (and redeploy) when the server is back.

Without the `ngrok-skip-browser-warning` header, ngrok's free plan may answer a browser with an HTML warning page instead of the backend's JSON. `frontend/lib/api.ts` sends the header on every request. Caddy ignores it, so the fallback needs only the variable change.

## Troubleshooting

These are the problems hit during the first deployment, plus the likely ones still ahead. More in [troubleshooting.md](troubleshooting.md#production-aws).

| Symptom | Cause | Fix |
|---|---|---|
| `ssh`: `Permission denied (publickey)` | Wrong IP (for example a guide's example address), or the instance was launched with a different key pair | Use `56.228.100.236`. Run `ssh-keygen -R <wrong IP>` to forget the wrong host. Check the instance's **Key pair name** is `truescale`. |
| `ssh`: `Connection timed out` | Your home IP changed, so the SSH rule no longer matches | Set the SSH rule's source to **My IP** again. |
| `no configuration file provided: not found` | The `docker compose` command ran on the PC, not the server | `ssh` into the server, `cd ~/truescale`, then run it. |
| `Caddyfile` or `compose.yaml` is missing in `~/truescale` (`grep: Caddyfile: No such file or directory`; in the first deployment, `sed: can't read Caddyfile`) | The deployment files weren't pushed to GitHub | Push from the PC, then `git pull` on the server. |
| `curl.exe` to `/health` prints nothing or times out; Caddy logs `Timeout during connect (likely firewall problem)` | Ports 80 and 443 aren't open in the security group | Add HTTP and HTTPS from `0.0.0.0/0` (Step 3), then `docker compose restart caddy`. |
| Caddy logs a certificate error for another name | The Caddyfile's host name doesn't match the Elastic IP | Fix the host name in the repository's Caddyfile, push, `git pull`, `docker compose restart caddy`. |
| Vercel won't save `NEXT_PUBLIC_API_URL` | The variable is the Secret type | Remove it and add it again as **Config**. |
| `docker compose ps` shows the backend `Restarting`, and `docker compose logs backend` says "Missing required environment variables" | `agent-service/.env` on the server is missing or incomplete (`restart: unless-stopped` keeps restarting it) | Compare it with `.env.example`, then `docker compose up -d --force-recreate backend`. |
| Database connection errors at startup | The direct Supabase address is IPv6-only | Use the **session pooler** URL in `DATABASE_URL`. |
| The browser console shows a CORS error | `ALLOWED_ORIGINS` doesn't match the site | Set it to exactly `https://truescale-flax.vercel.app` (no slash at the end), then `docker compose up -d --force-recreate backend`. |
| The trace appears all at once at the end | Caddy is buffering the stream | Check that `flush_interval -1` is in the Caddyfile, then `docker compose restart caddy`. |
| The backend restarts during scans, or `free -h` shows no free swap | Out of memory | Keep `MODEL3D_MAX_JOBS=1`. As a last resort, set `ENABLE_BROWSER=false`. |
| `Executable doesn't exist` from Playwright | Playwright versions don't match | The base image version in the Dockerfile must equal `playwright` in `uv.lock`. Change both together. |

## Risks

- **Stores may block AWS addresses more often than a home connection.** Some bot protection treats data-center IPs as suspicious, so you may see more 403 and 429 answers. Test the demo links live from AWS before Demo Day ([demo.md](demo.md)). Replay mode isn't affected.
- **sslip.io is a free third-party service.** If it's down, the host name stops working. A domain of our own would remove that dependency.
- **One small server.** Fine for a demo and a few users at a time, with no automatic scaling.
- **Credits run out after 6 months** or when the balance hits zero, whichever comes first.

What stays secure: SSH is open only to one IP, the backend port is reachable only by Caddy, and the secrets live only in `agent-service/.env` on the server, readable only by the `ubuntu` user. See [cost-and-safety.md](cost-and-safety.md#exposure-on-aws).

## Checklist for a public session

1. `curl.exe -m 10 https://56-228-100-236.sslip.io/health` prints `{"ok":true}` (if the instance was stopped, start it in the EC2 console first).
2. `docker compose ps` on the server shows `backend` and `caddy` running.
3. The server's `ALLOWED_ORIGINS` is `https://truescale-flax.vercel.app`.
4. The Vercel deployment's `NEXT_PUBLIC_API_URL` is `https://56-228-100-236.sslip.io`.
5. `scripts\preflight.ps1` passes ([demo.md](demo.md#pre-flight-checks)).
6. Afterwards: stop the instance if it won't be needed for a while ([Saving credits](#what-it-costs)).
