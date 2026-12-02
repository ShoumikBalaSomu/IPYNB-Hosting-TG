# All-in-one multi-stage, non-root IPYNB Hosting Server container (Frontend SPA + FastAPI Control Plane + Embedded Bot Supervisor).
# Runs cleanly under UID/GID 1000:1000 for Hugging Face Spaces, Render Free Web Service, and self-hosted Docker/Podman.
# Build from repository root:
#   docker build -f infra/docker/all-in-one.Dockerfile -t ipynb-allinone:local .

FROM node:22-alpine AS frontend-builder

WORKDIR /src/frontend

ARG VITE_BASE_PATH="/"
ARG VITE_API_BASE_URL=""
ARG VITE_WS_BASE_URL=""
ENV VITE_BASE_PATH=${VITE_BASE_PATH} \
    VITE_API_BASE_URL=${VITE_API_BASE_URL} \
    VITE_WS_BASE_URL=${VITE_WS_BASE_URL}

COPY frontend/package.json ./
COPY frontend/package-lock.json* ./
RUN if [ -f package-lock.json ]; then \
        npm ci --no-audit --no-fund; \
    else \
        npm install --no-audit --no-fund; \
    fi

COPY frontend/index.html frontend/tsconfig.json frontend/tsconfig.node.json frontend/vite.config.ts ./
COPY frontend/public/ ./public/
COPY frontend/src/ ./src/
RUN npm run build


FROM python:3.12-slim-bookworm AS python-builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY backend/requirements.txt ./backend-requirements.txt
COPY worker/requirements.txt ./worker-requirements.txt
RUN pip install --upgrade pip \
    && pip install -r ./backend-requirements.txt -r ./worker-requirements.txt


FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PATH="/opt/venv/bin:${PATH}" \
    HOME=/tmp \
    TMPDIR=/tmp \
    IPYTHONDIR=/tmp/ipython \
    JUPYTER_RUNTIME_DIR=/tmp/jupyter \
    HOST=0.0.0.0 \
    PORT=8000 \
    SERVE_STATIC_DIR=/app/frontend_dist \
    DATA_DIR=/app/data \
    WORKSPACES_DIR=/app/workspaces

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 app \
    && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
    && mkdir -p /app/data /app/workspaces /app/frontend_dist \
    && chown -R 1000:1000 /app

WORKDIR /app

COPY --from=python-builder /opt/venv /opt/venv
COPY --chown=1000:1000 backend/ ./backend/
COPY --chown=1000:1000 worker/ ./worker/
COPY --chown=1000:1000 templates/ ./templates/
COPY --from=frontend-builder --chown=1000:1000 /src/frontend/dist ./frontend_dist/

USER 1000:1000

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=3)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sh", "-c", "exec uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
