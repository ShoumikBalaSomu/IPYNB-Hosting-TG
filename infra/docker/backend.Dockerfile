# Multi-stage, non-root FastAPI Control Plane for IPYNB Hosting Server.
# Build from repository root:
#   docker build -f infra/docker/backend.Dockerfile -t ipynb-host-backend:local .

FROM python:3.12-slim-bookworm AS builder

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
RUN pip install --upgrade pip \
    && pip install -r ./backend-requirements.txt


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
    DATA_DIR=/app/data \
    WORKSPACES_DIR=/app/workspaces

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 65532 app \
    && useradd --uid 65532 --gid 65532 --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
    && mkdir -p /app/data /app/workspaces \
    && chown -R 65532:65532 /app/data /app/workspaces

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY backend/ ./backend/
COPY worker/ ./worker/

USER 65532:65532

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sh", "-c", "exec uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
