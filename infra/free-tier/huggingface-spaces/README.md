---
title: IPYNB Hosting Server
emoji: 🐍
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
license: mit
short_description: Control plane and bot supervisor for .ipynb Python & Telegram bots
---

# IPYNB Hosting Server — Hugging Face Docker Space (PRO Required)

> **Note:** Hugging Face Static Spaces remain free for everyone, while `sdk: docker` Spaces (`cpu-basic`) return `HTTP 402` unless your account has **Hugging Face PRO**. Use [Render Free](../render-control-plane.yaml) (`750 hrs/mo`, no credit card) or a free shell host like **Serv00** if you do not use HF PRO.

Deploy the complete **IPYNB Hosting Server** (React Dashboard + FastAPI Control Plane + Embedded Bot Supervisor) in a single container on Hugging Face Spaces (`2 vCPU, 16 GB RAM, 50 GB ephemeral disk`).

## Quick Setup in Your Hugging Face Space

1. Create a new Space on Hugging Face choosing **Docker** -> **Blank** (**CPU basic · 2 vCPU · 16 GB**).
2. Clone this repository, copy this folder's `Dockerfile` and `README.md` to the Space root, and push:

```bash
git clone https://github.com/ShoumikBalaSomu/IPYNB-Hosting-TG.git ipynb-hf-space
cd ipynb-hf-space
cp infra/free-tier/huggingface-spaces/Dockerfile ./Dockerfile
cp infra/free-tier/huggingface-spaces/README.md ./README.md
git add Dockerfile README.md
git commit -m "Configure Hugging Face Docker Space"
git push https://huggingface.co/spaces/<YOUR_HF_USER>/<YOUR_SPACE> main
```

## Space Secrets & Variables (Recommended for Persistence)

On first launch without Space Secrets, `entrypoint.sh` automatically generates and stores `JWT_SECRET`, `MASTER_KEY`, and `FEDERATION_TOKEN` inside `/tmp/ipynb_data/.runtime_secrets` (`chmod 600`) so the Space boots immediately.

To keep data and encrypted bot secrets across Space rebuilds or 48-hour sleep restarts:

- **Secrets** (`Settings -> Variables and secrets -> New secret`):
  - `JWT_SECRET` (random >= 32 chars)
  - `MASTER_KEY` (random >= 32 chars — keeps encrypted bot env vars readable across rebuilds)
  - `FEDERATION_TOKEN` (random >= 24 chars — if connecting external workers)
  - `DATABASE_URL` (optional free [Neon](https://neon.tech) or [Supabase](https://supabase.com) Postgres URL: `postgresql+asyncpg://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require`)
- **Variables** (`Settings -> Variables and secrets -> New variable`):
  - `CORS_ORIGINS` (optional comma-separated external UI origins, e.g. `https://<YOUR_USER>.github.io`; your Space's own `https://$SPACE_HOST` origin is added automatically)

## Free-Tier Operational Notes

- **48-Hour Sleep Policy**: Free HF Spaces pause after ~48 hours of zero inbound HTTP traffic. Keep a free uptime monitor pinging `GET https://<YOUR_USER>-<YOUR_SPACE>.hf.space/api/health` if running 24/7 bots, or pair with external persistent `DATABASE_URL` (Neon/Supabase).
- **Iframe Compatibility**: Configured with `ALLOW_EMBED_ORIGINS=https://huggingface.co`, `COOKIE_SAMESITE=none`, `COOKIE_SECURE=true`, and `TRUST_PROXY=true` so login cookies and CSRF protection work cleanly inside Hugging Face Space iframes and directly at `https://<YOUR_USER>-<YOUR_SPACE>.hf.space`.
