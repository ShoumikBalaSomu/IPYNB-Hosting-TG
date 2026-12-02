# Changelog

All notable changes to **IPYNB Hosting Server** are documented in this file.

## [0.1.0] - 2026-12-01

### Added
- **FastAPI Control Plane (`backend/app/`)**: Async SQLAlchemy database support (`sqlite+aiosqlite` local fallback and `postgresql+asyncpg` cloud Postgres), 55 REST endpoints across `auth`, `bots`, `notebooks`, `monitoring`, `nodes`, `webhooks`, and `audit`, plus WebSocket (`/ws/bots/{id}/logs`, `/ws/events`) and Server-Sent Events (`/api/bots/{id}/logs/stream`, `/api/monitoring/stream`) telemetry feeds.
- **Modular Security Layer (`backend/app/security/`)**: Argon2id password hashing, short-lived HttpOnly JWT auth with DB revocation, RFC 6238 TOTP 2FA + single-use backup codes, hierarchical RBAC (`admin`, `operator`, `viewer`), HMAC-signed double-submit CSRF protection, AES-256-GCM per-bot secrets vault with `bot_id:key_name` AAD binding and master-key rotation, SSRF DNS/IP firewall, nbformat v4/v5 bomb/traversal validation, non-blocking Python AST safety scanner, POSIX `rlimit` + `setsid` + hardened Docker/Podman CLI sandbox builder, security headers middleware, sliding-window rate limiter, and SHA-256 hash-chained audit trail.
- **AST-Extracted Bot Engine & Federated Worker (`worker/`)**: Empirically benchmarked `ast_python_worker` execution engine (`notebook_engine.py`, `runner.py`) with isolated per-bot virtualenvs, safe shell-free `%pip`/`!pip` extraction, inclusive `start_cell..end_cell` cell-range execution, exponential backoff restarts, zero-zombie process-group reaping, and `node_agent.py` with HTTP `/health`, `psutil` heartbeats, and automatic stale-node failover.
- **React 19 + TypeScript Control Dashboard (`frontend/`)**: Focused 3-question overview ("Are My Bots Up?", "How Healthy Are My Servers?", "What Needs Attention Now?") with progressive-disclosure drawers, live WebSocket/SSE console streaming, encrypted secret masking/reveal, Poka-Yoke destructive confirmation modals, optimistic lifecycle rollback, and light/dark WCAG AA themes.
- **Deployment & CI/CD Tooling (`infra/`, `.github/`, `scripts/`)**: Hardened multi-stage Dockerfiles (`UID/GID 65532`, read-only rootfs, `cap_drop: ALL`), Docker Compose stack, zero-cost federated templates (Oracle Always Free, Cloudflare Pages, Vercel, Render, Koyeb, Cloud Run, Azure Container Apps), GitHub Actions/GitLab/Bitbucket pipelines, secret scanner, and multi-remote Git scripts.
- **Verification & Benchmarks (`tests/`, `BENCHMARKS.md`, `SECURITY.md`)**: Security, backend, live Uvicorn+Worker E2E, Playwright desktop/mobile browser QA, and Vitest suites.
