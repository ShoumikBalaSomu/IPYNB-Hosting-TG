# Zero-Cost Federated Deployment Architecture ($0/Month Tier)

This guide covers deploying **IPYNB Hosting Server** across zero-cost cloud tiers with **24/7 always-on execution** on Oracle Cloud Always Free VMs and **automatic failover** across Render, Koyeb, Google Cloud Run, and Azure Container Apps standby workers.

---

## 1. Federated Zero-Cost Architecture

```mermaid
flowchart TB
    User["Operator Browser (HTTPS / WSS)"] --> Edge["Cloudflare Pages or Vercel (Free SPA Edge CDN)"]
    Edge -->|"REST + WebSocket/SSE"| CP["FastAPI Control Plane (Oracle Always Free VM / Docker)"]

    CP --> DB["Supabase or Neon Free Postgres (asyncpg TLS)"]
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

| Layer | Recommended Zero-Cost Provider | Fallback / Local Mode | Config Location |
| :--- | :--- | :--- | :--- |
| **Frontend SPA** | Cloudflare Pages (Free) or Vercel (Hobby) | Nginx unprivileged container (`:8080`) | [vercel.json](../infra/free-tier/vercel.json), [cloudflare-pages.md](../infra/free-tier/cloudflare-pages.md) |
| **Control Plane** | Oracle Cloud Always Free VM + Caddy/Nginx TLS | Local Docker Compose / Uvicorn (`:8000`) | [backend.Dockerfile](../infra/docker/backend.Dockerfile), [docker-compose.yml](../infra/docker-compose.yml) |
| **Database** | Neon or Supabase Free Postgres (`asyncpg`) | SQLite WAL (`sqlite+aiosqlite:///./data/ipynb_host.db`) | [backend/app/db.py](../backend/app/db.py) |
| **Cache / PubSub** | Upstash Free Redis (`rediss://...`) | In-process EventBus & rate limiter (`REDIS_URL=""`) | [.env.example](../.env.example) |
| **Primary Workers (24/7)** | Oracle Cloud Always Free ARM / AMD VMs | Local worker subprocess / Docker worker | [oracle-vm-bootstrap.sh](../infra/free-tier/oracle-vm-bootstrap.sh), [ipynb-worker.service](../infra/free-tier/systemd/ipynb-worker.service) |
| **Standby Workers** | Render, Koyeb, Cloud Run, Azure Container Apps | Additional Compose worker replicas | `infra/free-tier/*.yaml` |

---

## 2. Exact Free-Tier Quotas & Operational Caveats

| Platform | Monthly Free Quota | Sleep / Spin-Down / Cold-Start Caveat | Best Role |
| :--- | :--- | :--- | :--- |
| **Oracle Cloud Always Free (ARM `A1.Flex`)** | **4 OCPUs, 24 GB RAM**, 200 GB block storage, 10 TB egress | **Always-on 24/7 (no idle sleep)**. Home-region A1 stock can require retrying ADs during initial VM creation; active heartbeats keep VM non-idle. | **Primary 24/7 Bot Runner & Control Plane** |
| **Oracle Cloud Always Free (AMD `E2.1.Micro`)** | 2 VMs (1/8 OCPU, 1 GB RAM each) | Always-on 24/7; 1 GB RAM fits 1–3 lightweight bots (`SANDBOX_MAX_MEMORY_MB=256`). | **Secondary 24/7 Control Plane / Lightweight Node** |
| **Cloudflare Pages** | Unlimited static bandwidth/requests, 500 builds/mo | Static edge only; WebSockets connect directly to control plane via `VITE_WS_BASE_URL`. | **Primary Edge UI** |
| **Vercel Hobby** | 100 GB bandwidth, 6,000 build mins/mo | Personal/non-commercial hobby use only; static SPA rewrite via `infra/free-tier/vercel.json`. | **Alternative Edge UI** |
| **Neon Postgres** | 0.5 GB storage, 190 compute hours/mo | Scales to zero after 5 min idle (**~300–800 ms** cold start on first query). Active 5s control-plane checks keep compute warm while bots run. | **Managed Free Postgres** |
| **Supabase Postgres** | 500 MB DB, 5 GB egress/mo | Pauses after 7 days with zero DB activity. Regular uptime ticks prevent pause. | **Alternative Managed Postgres** |
| **Upstash Redis** | 256 MB storage, free monthly command quota (`rediss://`) | High-frequency loops can burn daily command caps; keep `REDIS_URL=""` on single-instance control planes to use zero-cost in-memory EventBus. | **Optional Multi-CP PubSub** |
| **Render Free Web Service** | 750 hours/mo, 512 MB RAM, 0.1 shared CPU | **Spins down after 15 min without inbound HTTP traffic** (`~30–60s` cold start). Background bots pause if suspended! | **Burst / Standby Failover Worker** |
| **Koyeb Free** | 1 free web service (`0.1 vCPU`, `512 MB RAM`, `2 GB SSD`) | Sleeps on prolonged HTTP inactivity; wakes on HTTP `/health` request. | **Standby Failover Worker** |
| **Google Cloud Run** | 2M requests, 360k GB-sec, 180k vCPU-sec/mo | With `minScale: 0` + `cpu-throttling: true`, CPU throttles outside HTTP requests (`1–3s` cold start). Use for short HTTP-driven standby work, not infinite background loops. | **Scale-to-Zero Standby** |
| **Azure Container Apps** | 2M requests, 360k GiB-sec, 180k vCPU-sec/mo | `minReplicas: 0` cold starts on HTTP trigger (`~2–5s`). | **Scale-to-Zero Standby** |

---

## 3. Heartbeat Registration, Keep-Alive & Automatic Failover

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

## 4. Provisioning Oracle Cloud Always Free (Primary 24/7 Runner)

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

## 5. Deploying Standby Workers & Edge Frontend

- **Render:** Connect the repo and create a Blueprint using [infra/free-tier/render.yaml](../infra/free-tier/render.yaml); set `CONTROL_PLANE_URL` and `FEDERATION_TOKEN` in Render's secret environment UI (`sync: false`).
- **Koyeb:** Create secrets `control-plane-url` and `federation-token`, then deploy [infra/free-tier/koyeb.yaml](../infra/free-tier/koyeb.yaml).
- **Google Cloud Run:** Build & push `infra/docker/worker.Dockerfile` to Artifact Registry, store `ipynb-control-plane-url` and `ipynb-federation-token` in Secret Manager, update the image URI in [infra/free-tier/cloudrun-service.yaml](../infra/free-tier/cloudrun-service.yaml), and run `gcloud run services replace infra/free-tier/cloudrun-service.yaml`.
- **Azure Container Apps:** Replace placeholder secret values at deploy time (or bind Azure Key Vault) and deploy with `az containerapp create --yaml infra/free-tier/azure-containerapp.yaml`.
- **Frontend:** Follow [infra/free-tier/cloudflare-pages.md](../infra/free-tier/cloudflare-pages.md) for Cloudflare Pages or copy [infra/free-tier/vercel.json](../infra/free-tier/vercel.json) for Vercel.

---

## 6. Migrating from Local `.env` / SQLite to Cloud Credentials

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

# Match exact deployed Cloudflare Pages / Vercel origin(s)
CORS_ORIGINS=https://your-app.pages.dev,https://your-app.vercel.app
COOKIE_SECURE=true
# Use 'none' (requires COOKIE_SECURE=true) when the SPA is hosted on Cloudflare Pages /
# Vercel on a different domain from the API; use 'lax' for same-origin reverse proxies.
COOKIE_SAMESITE=none
# Required behind reverse proxies (Cloudflare Tunnel, Nginx, Caddy, Render, Koyeb)
TRUST_PROXY=true
ENABLE_HSTS=true
```

3. **Initialize schema & migrate data:**
   - On startup, FastAPI (`init_db()` in `backend/app/db.py`) automatically creates all tables (`users`, `bots`, `notebook_versions`, `bot_env_vars`, `bot_logs`, `worker_nodes`, `node_jobs`, `metric_samples`, `uptime_checks`, `incidents`, `webhook_targets`, `audit_events`) in Postgres (including `v2.0.0` per-bot `access_mode`, `allowed_users`, `blocked_users`, `access_denied_message`, and `telegram_settings_json` columns).
   - Re-upload `.ipynb` files and re-enter bot env vars in the UI (or rotate keys with the Control Plane Master Key Rotation workflow if keeping an existing DB while rotating `MASTER_KEY`).
4. **Update worker nodes & verify:**
   - Update `CONTROL_PLANE_URL` and `FEDERATION_TOKEN` on your Oracle VM (`/etc/ipynb-worker/worker.env`) and standby platforms, then restart `ipynb-worker.service`.
   - Confirm `GET https://api.your-domain.example/api/health` returns `200 OK` with `"version": "2.0.0"` and `Strict-Transport-Security`, and your Oracle VM node appears as `Online` in the Server & Federation drawer.
