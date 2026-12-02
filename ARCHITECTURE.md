# System Architecture

**IPYNB Hosting Server** is a federated control plane and sandboxed execution runtime for hosting long-running Python bots, scrapers, and scheduled automations packaged as `.ipynb` notebooks.

## 1. High-Level Topology

```mermaid
flowchart LR
    UI["React 19 + Vite SPA (frontend/)"] -->|"HTTPS + HttpOnly JWT + X-CSRF-Token"| API["FastAPI Control Plane (backend/app/)"]
    UI <-->|"WSS /ws/events & /ws/bots/{id}/logs (SSE fallback)"| API
    API --> DB["SQLAlchemy Async (SQLite WAL or Postgres asyncpg)"]
    API --> Bus["EventBus (In-Memory or Redis PubSub)"]
    API --> Sup["Local BotSupervisor (subprocess / docker / podman)"]
    API <-->|"X-Federation-Token Heartbeats & Jobs"| Worker["Federated NodeAgent (worker/node_agent.py)"]
    Sup --> Runner["AST-Extracted Runner (worker/runner.py)"]
    Worker --> Runner
```

## 2. Core Components

### Control Plane (`backend/app/`)
- **`main.py` & `config.py`**: Configures Pydantic v2 `Settings` (`NoDecode` list parsing for `CORS_ORIGINS`), initializes async DB tables, starts `APScheduler`, spawns the background telemetry + stale-node failover loop (`_monitoring_loop`), and wires security middleware outermost-to-innermost (`CORSMiddleware` -> `SecurityHeadersMiddleware` -> `CSRFMiddleware` -> `RateLimitMiddleware`).
- **`db.py` & `models.py`**: 12 SQLAlchemy async tables (`users`, `revoked_tokens`, `worker_nodes`, `bots`, `notebook_versions`, `bot_env_vars`, `bot_logs`, `metric_samples`, `uptime_checks`, `incidents`, `alert_rules`, `webhook_targets`, `audit_logs`, `node_jobs`) compatible with both local SQLite (WAL mode, `busy_timeout=5000`) and cloud Postgres (`postgresql+asyncpg` with `sslmode` normalization).
- **Routers (`backend/app/routers/`)**:
  - `auth.py`: Bootstrap registration, Argon2id login, JWT refresh/logout DB revocation, TOTP 2FA setup/verify/disable, admin RBAC role management.
  - `bots.py`: `.ipynb` upload, SSRF-guarded Git import, Start/Stop/Restart/Force Kill, inclusive `start_cell..end_cell` execution, cron/interval schedules, AES-256-GCM env vars, searchable log queries/download, SSE & WebSocket log streaming.
  - `notebooks.py`: Immutable `NotebookVersion` history, parsed cell viewer, AST safety findings, and rollback.
  - `monitoring.py`: Single-shot dashboard overview, time-series metric queries, incident tracking/resolution, threshold alert rules, and global WS/SSE event streams.
  - `nodes.py`: Federated node registration, `psutil` heartbeat ingestion, job dispatch (`NodeJob` with in-memory secret decryption only on dispatch), node draining, and stale-node failover reconciliation.
  - `webhooks.py` & `audit.py`: SSRF-protected Discord/Telegram/Slack/HTTP webhooks, SHA-256 audit log viewer/verifier, and atomic AES-256-GCM master-key rotation.

### Security Layer (`backend/app/security/`)
See [SECURITY.md](SECURITY.md) for the complete STRIDE threat model and cryptographic specs. Every security primitive lives in a dedicated module (`password.py`, `jwt_auth.py`, `totp.py`, `csrf.py`, `vault.py`, `nb_validator.py`, `ast_scanner.py`, `ssrf.py`, `sandbox.py`, `headers.py`, `rate_limit.py`, `audit.py`).

### Sandboxed Notebook Engine & Federated Worker (`worker/`)
- **Why AST-Extracted Execution (`ast_python_worker`)**: Empirical benchmarks in [BENCHMARKS.md](docs/BENCHMARKS.md) demonstrated that `ast_python_worker` starts `12.59x` faster (`259.76 ms` vs `3271.38 ms`), consumes `4.51x` less idle RSS (`14.97 MB` vs `67.51 MB`), recovers from crashes `10.43x` faster (`213.29 ms` vs `2223.98 ms`), opens zero ZMQ listening sockets, and reports exact OS exit codes (`1`, `42`, `0`, `-9`) where `jupyter_client.KernelManager` traps exceptions and masks `SystemExit`.
- **`notebook_engine.py`**: Validates `%pip`/`!pip` lines without shell interpolation (metacharacter blocklist + `shlex.split` + `SAFE_PKG_RE`), blocks arbitrary shell/line magics, compiles selected code cells (`start_cell..end_cell`) via `ast.parse`, and provisions cached per-bot virtualenvs (`workspaces/<bot_id>/venv`).
- **`runner.py`**: Minimal stdlib-only child entrypoint that applies `resource.setrlimit` caps (`RLIMIT_CORE=0`, `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_CPU`, `RLIMIT_NOFILE`, `RLIMIT_NPROC`) and executes compiled cells in the main thread so `SIGTERM`/`SIGINT` handlers inside user notebooks fire reliably.
- **`node_agent.py`**: Registers federated workers over `X-Federation-Token`, exposes `GET /health` for cloud PaaS probes, streams `psutil` host & per-bot metrics, runs assigned jobs, and reaps child process groups (`os.killpg` `SIGTERM` -> grace timeout -> `SIGKILL`) with zero zombies.

### Frontend Control Plane (`frontend/`)
- React 19 + TypeScript + Vite 8 + Tailwind CSS 4 SPA structured around cognitive ergonomics:
  - Primary Overview answers three questions: **Are My Bots Up?**, **How Healthy Are My Servers?**, and **What Needs Attention Now?**.
  - Secondary workflows (control/schedule, live WS/SSE console, encrypted env vars, notebook cell/version inspector, server/federation metrics & webhooks, security/TOTP/audit) open in slide-over drawers (`SlideDrawer.tsx`).
  - Destructive actions (`Force Kill`, `Delete Bot`, `Rotate Master Key`, `Delete Node`) are gated by `ConfirmDangerModal.tsx` requiring exact phrase confirmation.

## 3. Infrastructure & Zero-Cost Federation (`infra/`)

See [docs/DEPLOYMENT_FREE_TIER.md](docs/DEPLOYMENT_FREE_TIER.md) for exact free-tier quotas, sleep/cold-start caveats, and `.env` SQLite-to-Postgres migration steps. Local containerized deployments use `infra/docker-compose.yml` (`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, non-root `65532:65532` backend/worker/sandbox and unprivileged Nginx `:8080`).
