# Zero-Cost Deployment Architecture ($0/Month Tiers)

This guide covers deploying **IPYNB Hosting Server** on **$0/month cloud tiers** — starting with **100% No-Credit-Card Stacks** (**Render Free**, **GitHub Pages**, **Neon/Supabase Postgres**, **Serv00 / Leapcell**) using either source builds or our public GHCR image (`ghcr.io/shoumikbalasomu/ipynb-hosting-tg:latest`), and scaling up to **24/7 always-on execution** and **automatic failover** across card-verified Always Free and PRO tiers.

---

## 1. Zero-Card vs. Card / Subscription Tiers

### 100% No-Credit-Card $0 Tiers

| Platform | Credit Card Required? | Monthly Free Quota | Sleep / Spin-Down / Operational Caveat | Best Role |
| :--- | :--- | :--- | :--- | :--- |
| **Render Free Web Service** | **No** | **750 instance hrs/mo** (`24x31 = 744h`), 512 MB RAM, 0.1 shared CPU | **Spins down after 15 min** without inbound HTTP traffic (`~30–60s` cold start); an external `<15m` `/api/health` ping keeps 1 service awake inside the 750h/mo budget. Ephemeral disk without external `DATABASE_URL`. | **Primary Zero-Card Control Plane + Starter Bot** (`render-control-plane.yaml`) or **Standby Worker** |
| **GitHub Pages** | **No** | 1 GB site size, 100 GB/mo soft bandwidth (public repos) | Static edge SPA only; connects to Render/Tunnel backend via `VITE_API_BASE_URL` or runtime **"Connect Remote Backend URL"** UI override. | **Primary Zero-Card Edge UI** |
| **Serv00 (`serv00.com`)** | **No** | FreeBSD shared shell & persistent processes | Requires account registration/approval; runs Python long-polling bots directly over SSH/tmux without Docker. | **Zero-Card Long-Polling Shell** |
| **Leapcell (`leapcell.io`)** | **No** | Free serverless hobby tier | Serverless HTTP requests (webhook bots) rather than uninterrupted background polling. | **Zero-Card Webhook Bot Host** |
| **Cloudflare Pages** | **No** | Unlimited static bandwidth/requests, 500 builds/mo | Static edge only; WebSockets connect directly to control plane via `VITE_WS_BASE_URL` or runtime URL override. | **Alternative Edge UI** |
| **Vercel Hobby** | **No** | 100 GB bandwidth, 6,000 build mins/mo | Personal/non-commercial hobby use only; static SPA rewrite via [infra/free-tier/vercel.json](../infra/free-tier/vercel.json). | **Alternative Edge UI** |
| **Neon Postgres** | **No** | 0.5 GB storage, 190 compute hours/mo | Scales to zero after 5 min idle (`~300–800 ms` cold start on first query). Active control-plane checks keep compute warm while bots run. | **Managed Zero-Card Postgres** (`DATABASE_URL`) |
| **Supabase Postgres** | **No** | 500 MB DB, 5 GB egress/mo | Pauses after 7 days with zero DB activity. Regular uptime ticks prevent pause. | **Alternative Zero-Card Postgres** |
| **Turso (libSQL)** | **No** | Free Starter tier (SQLite-compatible edge DB) | App uses `sqlite+aiosqlite` / `postgresql+asyncpg` natively; Turso requires an external local-file replica sync sidecar (`sqld`/libSQL sync), whereas Neon/Supabase plug directly into `DATABASE_URL`. | **Optional SQLite Edge Replication** |
| **Cloudflare Quick Tunnel (`trycloudflare.com`)** | **No** | Unlimited ephemeral HTTPS/WSS tunnel (no account required) | URL rotates whenever `cloudflared` restarts; ideal for instant local PC / Colab / Termux exposure to GitHub Pages UI. | **Zero-Card Local Tunnel** |

### Card-Verified Free & PRO-Gated Tiers

| Platform | Credit Card / Plan Required? | Monthly Quota | Sleep / Spin-Down / Operational Caveat | Best Role |
| :--- | :--- | :--- | :--- | :--- |
| **Oracle Cloud Always Free (ARM `A1.Flex` & AMD `E2.1.Micro`)** | **Yes** (card identity verification) | **4 OCPUs, 24 GB RAM** ARM + 2x `1 GB` AMD VMs, 200 GB storage, 10 TB egress | **Always-on 24/7 (no idle sleep)**. Home-region A1 stock can require retrying ADs during initial VM creation. | **Primary 24/7 Bot Runner & Control Plane** |
| **Google Cloud Run** | **Yes** (billing verification) | 2M requests, 360k GB-sec, 180k vCPU-sec/mo | With `minScale: 0` + `cpu-throttling: true`, CPU throttles outside HTTP requests (`1–3s` cold start). | **Scale-to-Zero Standby Worker** |
| **Azure Container Apps** | **Yes** (subscription verification) | 2M requests, 360k GiB-sec, 180k vCPU-sec/mo | `minReplicas: 0` cold starts on HTTP trigger (`~2–5s`). | **Scale-to-Zero Standby Worker** |
| **Koyeb Free** | **Yes** (card verification hold) | 1 free web service (`0.1 vCPU`, `512 MB RAM`, `2 GB SSD`) | Requires card verification at signup; scales to zero after inactivity, wakes on `/health`. | **Standby Failover Worker** |
| **Hugging Face Spaces (`cpu-basic` Docker SDK)** | **Hugging Face PRO** (live API returns `402` for non-PRO Docker Spaces) | **2 vCPU, 16 GB RAM**, 50 GB ephemeral disk | Static HTML/JS Spaces remain free without PRO, whereas `sdk: docker` requires HF PRO. Pauses after ~48h zero traffic. | **PRO-Tier Single Container** |

> **Optional Cache / PubSub:** [Upstash Redis](https://upstash.com/) offers a free `256 MB` tier (`rediss://...`); keep `REDIS_URL=""` on single-instance control planes (Hugging Face Spaces / Render Free) to use the zero-cost in-memory EventBus & rate limiter.

---

## 2. Zero-Card Stack Setup Instructions ($0, No Credit Card)

### Option A: Single Container on Hugging Face Spaces (Requires HF PRO for Docker SDK)

> **Policy Note:** Hugging Face Static Spaces are free for everyone, whereas `sdk: docker` Spaces now return `HTTP 402` unless your account has **Hugging Face PRO**. For $0 No-Card hosting, use **Option B (Render Free)** + optional external `/api/health` keep-alive or a free shell host like Serv00.

Runs the **React SPA + FastAPI Control Plane + Embedded Bot Supervisor** in a single hardened UID `1000:1000` container on port `7860`:

1. Create a new Space on Hugging Face choosing **Docker -> Blank** (**CPU basic · 2 vCPU · 16 GB**).
2. Clone this repo, copy the HF Space `Dockerfile` and `README.md` into the repo root, and push to your Space:

```bash
git clone https://github.com/ShoumikBalaSomu/IPYNB-Hosting-TG.git ipynb-hf-space
cd ipynb-hf-space
cp infra/free-tier/huggingface-spaces/Dockerfile ./Dockerfile
cp infra/free-tier/huggingface-spaces/README.md ./README.md
git add Dockerfile README.md
git commit -m "Configure Hugging Face Docker Space"
git push https://huggingface.co/spaces/<YOUR_HF_USER>/<YOUR_SPACE> main
```

3. **Zero-Config Boot vs. Persistent Secrets:**
   - On a brand-new Space with **no configured Secrets**, [infra/free-tier/huggingface-spaces/entrypoint.sh](../infra/free-tier/huggingface-spaces/entrypoint.sh) automatically generates `JWT_SECRET`, `MASTER_KEY`, and `FEDERATION_TOKEN` inside `/tmp/ipynb_data/.runtime_secrets` (`chmod 600`) and stores SQLite/workspaces under `/tmp/ipynb_data` (or `/data` if HF Persistent Storage exists), so the Space boots immediately without crashing.
   - To persist accounts, bots, and encrypted env vars across Space rebuilds or 48h sleeps, add these **Space Secrets** (`Settings -> Variables and secrets`):
     - `JWT_SECRET`, `MASTER_KEY` (`>= 32` chars each), `FEDERATION_TOKEN` (`>= 24` chars)
     - `DATABASE_URL`: your free Neon or Supabase Postgres URL (`postgresql+asyncpg://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require`)
   - HF Spaces defaults already set inside [infra/free-tier/huggingface-spaces/Dockerfile](../infra/free-tier/huggingface-spaces/Dockerfile): `PORT=7860`, `SERVE_STATIC_DIR=/app/frontend_dist`, `ALLOW_EMBED_ORIGINS=https://huggingface.co`, `APP_ENV=production`, `TRUST_PROXY=true`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE=none`, `ENABLE_HSTS=true`.

### Option B: GitHub Pages UI + Render Free Control Plane + Neon Postgres ($0, No Card)

1. **Create Free Postgres (`DATABASE_URL`):**
   - Create a free project on [Neon](https://neon.tech) (or [Supabase](https://supabase.com)) and copy the Postgres connection URI (`postgresql+asyncpg://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require`).
2. **Deploy Control Plane on Render Free:**
   - In Render, click **New -> Blueprint**, connect your fork/repo, and select [infra/free-tier/render-control-plane.yaml](../infra/free-tier/render-control-plane.yaml).
   - Render auto-generates 44-char `JWT_SECRET`, `MASTER_KEY`, and `FEDERATION_TOKEN` (`generateValue: true`), sets `SERVE_STATIC_DIR=/app/frontend_dist`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE=none`, `TRUST_PROXY=true`, `ENABLE_HSTS=true`, and checks `GET /api/health`.
   - Paste your `DATABASE_URL` and set `CORS_ORIGINS=https://<YOUR_GITHUB_USER>.github.io,https://<YOUR_RENDER_SERVICE>.onrender.com`.
3. **Deploy Frontend UI on GitHub Pages (`.github/workflows/pages.yml`):**
   - Open your GitHub repository **Settings -> Pages -> Source: GitHub Actions**.
   - Optional: set GitHub Repository Variables `VITE_API_BASE_URL=https://<YOUR_RENDER_SERVICE>.onrender.com` and `VITE_WS_BASE_URL=wss://<YOUR_RENDER_SERVICE>.onrender.com` before running the **Deploy Frontend to GitHub Pages** workflow (`.github/workflows/pages.yml`, `VITE_BASE_PATH=/IPYNB-Hosting-TG/`).
   - **Zero-Rebuild Runtime Override:** Even without setting build variables, open your GitHub Pages URL (`https://<YOUR_GITHUB_USER>.github.io/IPYNB-Hosting-TG/`), expand **"Connect Remote Backend URL"** on the sign-in screen, and paste your Render, Hugging Face Space, or Cloudflare Quick Tunnel `https://...` URL!

### Bonus: Instant Local / Colab Backend + Cloudflare Quick Tunnel ($0, No Card)

```bash
# Terminal 1: Start local single-container or Uvicorn control plane
.venv/bin/uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

# Terminal 2: Expose over HTTPS/WSS with zero account or credit card
cloudflared tunnel --url http://127.0.0.1:8000
```

Set `CORS_ORIGINS=https://<YOUR_GITHUB_USER>.github.io`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE=none`, `TRUST_PROXY=true` on the backend, then paste the printed `https://*.trycloudflare.com` URL into the GitHub Pages **"Connect Remote Backend URL"** panel.

---

## 3. Federated Zero-Cost Architecture (24/7 Oracle + Multi-Cloud Failover)

```mermaid
flowchart TB
    User["Operator Browser (HTTPS / WSS)"] --> Edge["GitHub Pages / Cloudflare Pages / Vercel (Free SPA CDN)"]
    Edge -->|"REST + WebSocket/SSE"| CP["FastAPI Control Plane (HF Space / Render / Oracle VM)"]

    CP --> DB["Neon or Supabase Free Postgres (asyncpg TLS)"]
    CP --> Cache["Upstash Free Redis TLS (Optional PubSub / Rate-Limit)"]

    subgraph Compute["Federated Worker Plane (Heartbeat + Job Polling)"]
        Oracle["Oracle Always Free ARM A1.Flex (Primary 24/7: 4 OCPU / 24 GB RAM)"]
        Render["Render Free Web Service (Standby: /health wake)"]
        Koyeb["Koyeb Free Instance (Standby: /health wake)"]
        CloudRun["Google Cloud Run (Standby: scale-to-zero)"]
        AzureCA["Azure Container Apps (Standby: scale-to-zero)"]
    end

    Oracle <-->|"X-Federation-Token Heartbeat (5s) + Job Poll"| CP
    Render <-->|"Heartbeat + Failover Poll"| CP
    Koyeb <-->|"Heartbeat + Failover Poll"| CP
    CloudRun <-->|"Heartbeat + Failover Poll"| CP
    AzureCA <-->|"Heartbeat + Failover Poll"| CP
```

### Component Split

| Layer | Zero-Card Provider | Always-On / Fallback Provider | Config Location |
| :--- | :--- | :--- | :--- |
| **Single-Container Stack** | Render Free (`render-control-plane.yaml`, `all-in-one.Dockerfile`) | Local Docker / `ghcr.io/shoumikbalasomu/ipynb-hosting-tg:latest` / HF Spaces (PRO) | [all-in-one.Dockerfile](../infra/docker/all-in-one.Dockerfile), [huggingface-spaces/](../infra/free-tier/huggingface-spaces/README.md), [render-control-plane.yaml](../infra/free-tier/render-control-plane.yaml) |
| **Frontend SPA** | GitHub Pages, Cloudflare Pages, Vercel Hobby | Nginx unprivileged container (`:8080`) | [pages.yml](../.github/workflows/pages.yml), [cloudflare-pages.md](../infra/free-tier/cloudflare-pages.md), [vercel.json](../infra/free-tier/vercel.json) |
| **Control Plane** | Render Free (`render-control-plane.yaml`) | Oracle Cloud Always Free VM + Caddy/Nginx TLS, HF Spaces (PRO) | [backend.Dockerfile](../infra/docker/backend.Dockerfile), [docker-compose.yml](../infra/docker-compose.yml) |
| **Database** | Neon or Supabase Free Postgres (`asyncpg`) | SQLite WAL (`sqlite+aiosqlite:///./data/ipynb_host.db`) | [backend/app/db.py](../backend/app/db.py) |
| **Cache / PubSub** | Upstash Free Redis (`rediss://...`) | In-process EventBus & rate limiter (`REDIS_URL=""`) | [.env.example](../.env.example) |
| **Primary Workers (24/7)** | Local PC / Tunnel | Oracle Cloud Always Free ARM / AMD VMs | [oracle-vm-bootstrap.sh](../infra/free-tier/oracle-vm-bootstrap.sh), [ipynb-worker.service](../infra/free-tier/systemd/ipynb-worker.service) |
| **Standby Workers** | Render (`render.yaml`) | Koyeb, Cloud Run, Azure Container Apps | `infra/free-tier/*.yaml` |

---

## 4. Heartbeat Registration, Keep-Alive & Automatic Failover

### How Federation & Failover Work

1. **Registration & Heartbeats (`worker/node_agent.py`):**
   - Each worker authenticates using `X-Federation-Token: <FEDERATION_TOKEN>` against `CONTROL_PLANE_URL`.
   - Every `NODE_HEARTBEAT_INTERVAL_SECONDS` (default `5s`), the worker reports host `psutil` CPU %, RAM %, disk/network counters, and per-bot PID metrics.
   - Simultaneously, the worker serves `GET /health` on `0.0.0.0:${PORT:-${NODE_HEALTH_PORT:-8080}}` so cloud PaaS health probes stay green.
2. **Stale Node Detection & Reassignment (`backend/app/services/uptime.py`):**
   - If a worker misses heartbeats for longer than `NODE_HEARTBEAT_TIMEOUT_SECONDS` (default `30s`), the control plane marks the node `Offline`, opens a `critical` incident, and dispatches `node.offline` webhook alerts (Discord / Telegram / Slack / HTTP).
   - For every bot on that node with `desired_state == "running"`, `select_healthy_node()` selects a healthy node with available slot capacity (`current_bots < max_bots`), transitions the bot to `Degraded/Restarting`, queues a `start` job (`payload.reason = "failover"`), and emits `failover.triggered` over WebSocket + webhooks.
3. **Waking Standby Nodes (Render / Koyeb / Cloud Run / Azure):**
   - Before shifting load to a sleeping standby node (e.g. Render after 15m idle or Cloud Run at `minScale=0`), send a `GET https://<standby-worker-url>/health` probe (via your external uptime monitor or failover hook). Once booted, `node_agent.py` immediately registers as `Online` and polls `/api/nodes/{id}/jobs`.

---

## 5. Provisioning Oracle Cloud Always Free (Primary 24/7 Runner)

1. Provision an **Ubuntu 24.04 ARM** or **Oracle Linux 9** `VM.Standard.A1.Flex` instance (up to 4 OCPUs / 24 GB RAM across your free quota).
2. SSH into the VM and run the bootstrap script:

```bash
sudo ./infra/free-tier/oracle-vm-bootstrap.sh \
  --repo-url https://github.com/YOUR_ORG/YOUR_REPO.git \
  --branch main \
  --node-name oracle-arm-primary \
  --region us-ashburn-1 \
  --max-bots 16
```

3. Edit `/etc/ipynb-worker/worker.env` (`chmod 0640`, never committed) and set your real `CONTROL_PLANE_URL` and `FEDERATION_TOKEN`.
4. Start and verify the systemd service:

```bash
sudo systemctl start ipynb-worker.service
sudo systemctl status ipynb-worker.service
sudo journalctl -u ipynb-worker.service -f
```

> **Note:** On Oracle Cloud, only expose inbound ports (`80`/`443`) on the VCN Security List and host firewall (`ufw`/`firewalld`) for the **control plane**. Worker nodes only require **outbound** HTTPS to `CONTROL_PLANE_URL`.

---

## 6. Deploying Standby Workers & Alternative Edge Frontends

- **Render Standby Worker:** Connect the repo and create a Blueprint using [infra/free-tier/render.yaml](../infra/free-tier/render.yaml); set `CONTROL_PLANE_URL` and `FEDERATION_TOKEN` in Render's secret environment UI (`sync: false`).
- **Koyeb:** Create secrets `control-plane-url` and `federation-token`, then deploy [infra/free-tier/koyeb.yaml](../infra/free-tier/koyeb.yaml).
- **Google Cloud Run:** Build & push `infra/docker/worker.Dockerfile` to Artifact Registry, store `ipynb-control-plane-url` and `ipynb-federation-token` in Secret Manager, update the image URI in [infra/free-tier/cloudrun-service.yaml](../infra/free-tier/cloudrun-service.yaml), and run `gcloud run services replace infra/free-tier/cloudrun-service.yaml`.
- **Azure Container Apps:** Replace placeholder secret values at deploy time (or bind Azure Key Vault) and deploy with `az containerapp create --yaml infra/free-tier/azure-containerapp.yaml`.
- **Cloudflare Pages / Vercel:** Follow [infra/free-tier/cloudflare-pages.md](../infra/free-tier/cloudflare-pages.md) for Cloudflare Pages or copy [infra/free-tier/vercel.json](../infra/free-tier/vercel.json) for Vercel.

---

## 7. Migrating from Local `.env` / SQLite to Cloud Credentials

When upgrading from local development (`sqlite+aiosqlite`, blank secrets) to production free-tier cloud services:

1. **Generate strong runtime secrets** (never reuse dev defaults):

```bash
python3 -c 'import secrets; print("JWT_SECRET=" + secrets.token_urlsafe(48)); print("MASTER_KEY=" + secrets.token_urlsafe(48)); print("FEDERATION_TOKEN=" + secrets.token_urlsafe(36))'
```

2. **Copy `.env.example` to `.env`** (`chmod 600 .env`, gitignored) and configure production values:

```ini
APP_ENV=production
HOST=0.0.0.0
PORT=8000

# Neon / Supabase Postgres (db.py normalizes postgres:// and sslmode=require for asyncpg)
DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require

# Optional Upstash Redis (leave empty to save free quota on single control plane)
REDIS_URL=

# Generated secrets (required >= 32 chars for JWT/MASTER_KEY, >= 24 for FEDERATION_TOKEN)
JWT_SECRET=...
MASTER_KEY=...
FEDERATION_TOKEN=...

# Match exact deployed GitHub Pages / Cloudflare Pages / Vercel / Render / HF origin(s)
CORS_ORIGINS=https://your-user.github.io,https://your-app.pages.dev
COOKIE_SECURE=true
# Use 'none' (requires COOKIE_SECURE=true) when the SPA is hosted on GitHub Pages /
# Cloudflare Pages / Vercel on a different domain from the API, or inside an HF Space iframe;
# use 'lax' for standalone same-origin reverse proxies.
COOKIE_SAMESITE=none
# Required behind reverse proxies (HF Spaces, Render, Cloudflare Tunnel, Nginx, Caddy)
TRUST_PROXY=true
ENABLE_HSTS=true

# Optional: serve bundled frontend/dist directly from FastAPI & allow HF Space iframe embedding
SERVE_STATIC_DIR=/app/frontend_dist
ALLOW_EMBED_ORIGINS=https://huggingface.co
```

3. **Initialize schema & migrate data:**
   - On startup, FastAPI (`init_db()` in `backend/app/db.py`) automatically creates all tables (`users`, `bots`, `notebook_versions`, `bot_env_vars`, `bot_logs`, `worker_nodes`, `node_jobs`, `metric_samples`, `uptime_checks`, `incidents`, `webhook_targets`, `audit_events`) in Postgres (including `v2.0.0` per-bot `access_mode`, `allowed_users`, `blocked_users`, `access_denied_message`, and `telegram_settings_json` columns).
   - Re-upload `.ipynb` files and re-enter bot env vars in the UI (or rotate keys with the Control Plane Master Key Rotation workflow if keeping an existing DB while rotating `MASTER_KEY`).
4. **Update worker nodes & verify:**
   - Update `CONTROL_PLANE_URL` and `FEDERATION_TOKEN` on your Oracle VM (`/etc/ipynb-worker/worker.env`) and standby platforms, then restart `ipynb-worker.service`.
   - Confirm `GET https://api.your-domain.example/api/health` returns `200 OK` with `"database": "ok"` and `Strict-Transport-Security`, and your worker node appears as `Online` in the Server & Federation drawer.
