# Multi-stage federated worker node agent + supervised Python runtime.
# Runs strictly non-root (UID/GID 65532) with tini signal reaping so bot
# child processes are cleanly terminated and reaped without zombies.
# Build from repository root:
#   docker build -f infra/docker/worker.Dockerfile -t ipynb-host-worker:local .

FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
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
    NODE_HEALTH_PORT=8080 \
    WORKSPACES_DIR=/app/workspaces

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 65532 worker \
    && useradd --uid 65532 --gid 65532 --create-home --home-dir /home/worker --shell /usr/sbin/nologin worker \
    && mkdir -p /app/workspaces \
    && chown -R 65532:65532 /app/workspaces

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY backend/app/__init__.py ./backend/app/__init__.py
COPY backend/app/security/ ./backend/app/security/
COPY worker/ ./worker/

USER 65532:65532

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('PORT') or os.environ.get('NODE_HEALTH_PORT', '8080'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "worker.node_agent"]
