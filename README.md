# IPYNB Hosting Server

A self-hostable control plane and federated execution runtime for hosting long-running Python bots, scrapers, and scheduled jobs packaged as `.ipynb` notebooks.

Built with FastAPI, SQLAlchemy Async (SQLite WAL or Postgres), a lightweight AST-extracted Python runner, and a React 19 + TypeScript dashboard.

## Core Features

1. **IPYNB Bot Hosting**: Upload `.ipynb` files (or import via SSRF-guarded Git URLs), run nbformat v4/v5 schema & non-blocking AST safety scans, provision cached per-bot virtualenvs (`requirements.txt` and shell-safe `%pip`/`!pip`), and supervise long-running processes with configurable exponential backoff and zero-zombie process-group reaping (`SIGTERM` -> timeout -> `SIGKILL`).
2. **Server & Bot Telemetry**: Real-time `psutil` CPU, RAM, disk I/O, and network I/O sampling across the local host and federated worker nodes, stored as time-series samples with configurable threshold alert rules.
3. **Granular Notebook Control**: Start, Stop, Restart, Force Kill (Poka-Yoke guarded), full-notebook or inclusive cell-range runs (`start_cell..end_cell`), cron/interval `APScheduler` triggers, live WebSocket + SSE `stdout`/`stderr` log streaming with search and download, AES-256-GCM encrypted per-bot env vars (masked in API/UI until explicit reveal), and immutable notebook version history with rollback.
4. **Per-Bot Access Control & Telegram Bot API 10.5**: Choose per hosted bot whether **Everyone**, an explicit **Allowlist** (Telegram user IDs, `@usernames`, or group chat IDs), or **Owner Only** can use the bot (with blocklist override), manage Telegram Bot API 10.5 settings (`setMySettings`, `BotFullInfo`, topic sidebar, callback mode) directly from the dashboard, and bootstrap quickly with `templates/telegram_bot_api_10_5_starter.ipynb` + `worker.telegram_sdk`.
5. **Real-Time Uptime & Federation**: Continuous heartbeats, live WebSocket status events (`Online`, `Starting`, `Degraded/Restarting`, `Stopped`, `Crashed`), 24h/7d/30d uptime SLAs, incident logs with plain-English error explanations, Discord/Telegram/Slack/HTTP webhook alerts, and automatic failover across federated worker nodes (`worker/node_agent.py`).

## Runtime Engine Decision

`ast_python_worker` is locked as the production bot engine over `jupyter_client.KernelManager` based on local empirical benchmarks ([docs/BENCHMARKS.md](docs/BENCHMARKS.md)):

| Metric | `jupyter_client.KernelManager` | `ast_python_worker` | Delta |
| --- | ---: | ---: | --- |
| Cold-Start Latency (mean) | `3271.38 ms` | **`259.76 ms`** | `12.59x` faster |
| Idle RSS RAM (mean) | `67.51 MB` | **`14.97 MB`** | `4.51x` lower RAM |
| Crash Detect + Restart Recovery | `2223.98 ms` | **`213.29 ms`** | `10.43x` faster |
| Log Delivery Latency (mean) | `4.468 ms` | **`0.929 ms`** | `4.81x` faster |
| OS Exit Code Accuracy | Inaccurate (`null`) | **Accurate (`0`, `1`, `42`, `-9`)** | Native process exit semantics |

## Quickstart (Local Zero-Config)

### 1. Backend & Federated Worker

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt -r worker/requirements.txt
cp .env.example .env

# Terminal 1: FastAPI control plane (defaults to SQLite WAL under ./data/)
.venv/bin/uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

# Terminal 2 (optional): Federated worker node agent
.venv/bin/python -m worker.node_agent
```

### 2. Frontend UI

```bash
cd frontend
npm ci
npm run dev
```

Open `http://localhost:5173`. On first launch with an empty database, the UI prompts you to register the initial **Admin** account.

### 3. Docker Compose Stack (Hardened)

```bash
cp .env.example .env
docker compose -f infra/docker-compose.yml up --build
```

Runs Postgres 16, Redis 7, FastAPI control plane, federated worker, and an unprivileged Nginx SPA (`http://127.0.0.1:8080`) with `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, and resource/PID limits.

## 100% No-Credit-Card $0 Cloud Quickstart

Deploy the entire control plane + UI for **$0/month with zero credit card required** using either option below (see [docs/DEPLOYMENT_FREE_TIER.md](docs/DEPLOYMENT_FREE_TIER.md) for the complete provider comparison with a **Credit Card Required?** matrix):

### Option A: 1-Click Single Container on Hugging Face Spaces (2 vCPU, 16 GB RAM, 50 GB Disk, $0, No Card)

```bash
git clone https://github.com/ShoumikBalaSomu/IPYNB-Hosting-TG.git ipynb-hf-space
cd ipynb-hf-space
cp infra/free-tier/huggingface-spaces/Dockerfile ./Dockerfile
cp infra/free-tier/huggingface-spaces/README.md ./README.md
git add Dockerfile README.md
git commit -m "Configure Hugging Face Docker Space"
git push https://huggingface.co/spaces/<YOUR_HF_USER>/<YOUR_SPACE> main
```

- Boots immediately out of the box (`entrypoint.sh` generates `0600` runtime secrets under `/tmp/ipynb_data/.runtime_secrets` if Space Secrets are unset) on port `7860` with `SERVE_STATIC_DIR=/app/frontend_dist` and `ALLOW_EMBED_ORIGINS=https://huggingface.co`.
- Add Space Secrets `JWT_SECRET`, `MASTER_KEY`, `FEDERATION_TOKEN`, and `DATABASE_URL` (free [Neon](https://neon.tech) / [Supabase](https://supabase.com) Postgres) in Space Settings so state survives rebuilds and 48h sleep pauses.

### Option B: GitHub Pages UI + Render Free Control Plane + Neon Postgres ($0, No Card)

1. Provision a free Postgres DB on **Neon** or **Supabase** (`DATABASE_URL`).
2. Deploy [infra/free-tier/render-control-plane.yaml](infra/free-tier/render-control-plane.yaml) as a Render Blueprint (`plan: free`, `all-in-one.Dockerfile`, auto-generated secrets via `generateValue: true`, `/api/health` probe); paste `DATABASE_URL` and `CORS_ORIGINS=https://<YOUR_USER>.github.io,https://<YOUR_SERVICE>.onrender.com`.
3. Enable **GitHub Pages -> Source: GitHub Actions** (deploys automatically via [.github/workflows/pages.yml](.github/workflows/pages.yml) with `VITE_BASE_PATH=/IPYNB-Hosting-TG/`), then connect directly in the browser via optional repo Variables (`VITE_API_BASE_URL` / `VITE_WS_BASE_URL`) or the login screen's **"Connect Remote Backend URL"** panel.

| Stack Tier | Credit Card Required? | Compute / Storage Highlights |
| --- | --- | --- |
| **Hugging Face Spaces / GitHub Pages / Render Free / Cloudflare Pages / Vercel Hobby / Neon / Supabase / Turso / Cloudflare Quick Tunnel** | **No ($0, Zero Card)** | 16 GB Docker Space, global static UI CDN, Render Free control plane, managed Postgres, instant Quick Tunnel |
| **Oracle Cloud Always Free / Google Cloud Run / Azure Container Apps / Koyeb** | **Yes (card/identity verification, $0 Always Free)** | 24/7 always-on ARM A1.Flex VMs (24 GB RAM) & scale-to-zero standby workers |

## Security & Operations

- **Security Model**: Argon2id passwords, short-lived HttpOnly JWTs with DB revocation, optional RFC 6238 TOTP 2FA + single-use recovery codes, RBAC (`admin`, `operator`, `viewer`), signed double-submit CSRF protection, AES-256-GCM vault with `bot_id:key_name` AAD binding and master-key rotation, DNS/IP SSRF firewall, POSIX `rlimit` + container sandbox CLI builder, and SHA-256 hash-chained audit logs. See [SECURITY.md](SECURITY.md).
- **Zero-Cost Cloud Federation**: See [docs/DEPLOYMENT_FREE_TIER.md](docs/DEPLOYMENT_FREE_TIER.md) and `infra/free-tier/` for full details on both **No-Credit-Card** stacks (HF Spaces, GitHub Pages, Render Free, Cloudflare Pages/Tunnel, Vercel, Neon, Supabase, Turso) and **Card-Verified Always Free** runners (Oracle Cloud Always Free, Koyeb, Cloud Run, Azure Container Apps).
- **Architecture & Contributing**: See [ARCHITECTURE.md](ARCHITECTURE.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## Verification Commands

```bash
# Security, backend, and full-stack live E2E + Playwright browser QA
.venv/bin/pytest tests/ -v

# Static security analysis and secret scan
.venv/bin/bandit -r backend worker -ll
python3 scripts/secret_scan.py

# Frontend checks
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
```

## License

[MIT](LICENSE)
