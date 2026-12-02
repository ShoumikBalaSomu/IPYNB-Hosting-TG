# Cloudflare Pages Zero-Cost Edge Deployment Guide

Serve the `frontend/` React + Vite SPA globally on Cloudflare Pages ($0/month, unlimited static bandwidth on Free plan) while connecting to your Oracle Cloud Always Free / federated FastAPI control plane.

## 1. Cloudflare Pages Build Settings

| Setting | Value |
| :--- | :--- |
| **Framework preset** | `Vite` (or `None`) |
| **Root directory** | `frontend` (leave `/` if using root script below) |
| **Build command** | `npm ci && npm run build` |
| **Build output directory** | `dist` |
| **Node.js version** | `22` (set env var `NODE_VERSION=22`) |

> **Alternative from repo root:** set build command `cd frontend && npm ci && npm run build` and output directory `frontend/dist`.

## 2. Build-Time Environment Variables

Set these in **Cloudflare Pages -> Settings -> Environment variables** (Production and Preview):

```text
NODE_VERSION=22
VITE_API_BASE_URL=https://api.your-domain.example
VITE_WS_BASE_URL=wss://api.your-domain.example
```

- When omitted (`""`), the SPA uses same-origin `/api` and `/ws` paths (ideal for local Vite proxy or Docker Nginx reverse proxy).
- On your backend control plane (`.env`), include your `https://<project>.pages.dev` and custom domain in `CORS_ORIGINS` (also enforced by `WS /ws/events` and `WS /ws/bots/{id}/logs` CSWSH origin checks), and set `COOKIE_SECURE=true`, `COOKIE_SAMESITE=none` (required for cross-origin cookies between Pages and a separate API domain), `TRUST_PROXY=true`, and `ENABLE_HSTS=true`.

## 3. SPA Routing & Security Headers

Cloudflare Pages automatically serves `/index.html` with `200 OK` for client-side routes whenever no `404.html` exists in `frontend/dist/`.

To enforce hardened browser headers and immutable asset caching on Cloudflare Pages, place a `_headers` file inside `frontend/public/_headers` (or publish output) with:

```text
/*
  X-Content-Type-Options: nosniff
  X-Frame-Options: DENY
  Referrer-Policy: strict-origin-when-cross-origin
  Permissions-Policy: camera=(), microphone=(), geolocation=()

/assets/*
  Cache-Control: public, max-age=31536000, immutable
```

## 4. Direct Wrangler CLI Deploy (Preview / Production)

```bash
cd frontend
npm ci
VITE_API_BASE_URL="https://api.your-domain.example" \
VITE_WS_BASE_URL="wss://api.your-domain.example" \
npm run build

# Preview deployment first (verify health before production promotion):
npx wrangler pages deploy dist --project-name ipynb-hosting-ui --branch preview

# Production promotion after explicit verification:
npx wrangler pages deploy dist --project-name ipynb-hosting-ui --branch main
```

## 5. Free-Tier Quotas & Caveats

- **Builds:** 500 builds/month on Cloudflare Pages Free; 1 concurrent build.
- **Bandwidth & Requests:** Unlimited static asset requests/bandwidth on Pages Free (subject to Cloudflare Terms for non-HTML media).
- **WebSockets:** Static Pages does not proxy WebSockets; set `VITE_WS_BASE_URL` directly to your TLS-terminated control plane (`wss://...` via Cloudflare Tunnel, Caddy, or Nginx).
