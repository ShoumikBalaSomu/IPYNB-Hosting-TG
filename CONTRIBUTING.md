# Contributing to IPYNB Hosting Server

Thanks for helping improve IPYNB Hosting Server. We keep changes focused, verifiable, and free of hardcoded secrets.

## Local Development Setup

### Prerequisites

- Python `>= 3.11`
- Node.js `>= 22` and `npm`
- Optional: Docker + Docker Compose v2 for container testing

### Backend & Worker Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt -r worker/requirements.txt
.venv/bin/pip install pytest pytest-asyncio bandit pip-audit
cp .env.example .env
```

Start the FastAPI control plane and an optional local federated worker:

```bash
.venv/bin/uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
.venv/bin/python -m worker.node_agent
```

### Frontend Setup

```bash
cd frontend
npm ci
npm run dev
```

Vite serves the UI at `http://localhost:5173` and proxies `/api` and `/ws` requests to `http://127.0.0.1:8000`.

## Verification Checklist Before Opening a PR

Run all relevant checks locally before pushing:

```bash
# 1. Secret & credential file scan
python3 scripts/secret_scan.py

# 2. Static security scan
.venv/bin/bandit -r backend worker -ll

# 3. Security, backend, and E2E tests
.venv/bin/pytest tests/ -v

# 4. Frontend typecheck, lint, unit tests, and build
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
```

## Coding & Security Conventions

- **No committed secrets**: Never commit `.env`, `.dev.vars`, private keys, tokens, or real database/webhook credentials.
- **Security boundaries**: Keep cryptographic primitives, SSRF rules, AST scanning, RBAC, CSRF, and sandbox wrappers isolated in `backend/app/security/`.
- **Why comments**: Explain non-obvious constraints (e.g. process-group reaping, `RLIMIT_AS` sizing, or double-submit CSRF exemptions) instead of restating code line-by-line.
- **Small, tested PRs**: Include a regression test in `tests/security/`, `tests/backend/`, `tests/e2e/`, or `frontend/tests/` for every bug fix or new endpoint.
