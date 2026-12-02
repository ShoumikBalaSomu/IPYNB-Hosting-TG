# Hardened minimal .ipynb execution container compatible with
# backend/app/security/sandbox.py build_container_command():
#   --user 65532:65532 --cap-drop=ALL --security-opt=no-new-privileges
#   --read-only --tmpfs /tmp:rw,noexec,nosuid --pids-limit ... --network=none
#
# Build from repository root:
#   docker build -f infra/docker/sandbox-runner.Dockerfile -t ipynb-sandbox-runner:1.0.0 .

FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

# Pre-install runtime libraries needed when running with --network=none.
RUN pip install --upgrade pip \
    && pip install \
        "nbformat>=5.10.4" \
        "psutil>=6.0.0" \
        "httpx>=0.27.0" \
        "ipykernel>=6.29.5"


FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONNOUSERSITE=1 \
    PATH="/opt/venv/bin:/usr/local/bin:/usr/bin:/bin" \
    HOME=/workspace \
    TMPDIR=/tmp \
    IPYTHONDIR=/tmp/ipython \
    JUPYTER_RUNTIME_DIR=/tmp/jupyter

RUN groupadd --gid 65532 sandbox \
    && useradd --uid 65532 --gid 65532 --no-create-home --home-dir /workspace --shell /usr/sbin/nologin sandbox \
    && mkdir -p /workspace /app/worker \
    && chown -R 65532:65532 /workspace

COPY --from=builder /opt/venv /opt/venv
COPY worker/notebook_engine.py worker/runner.py /app/worker/

WORKDIR /workspace

USER 65532:65532

# Empty entrypoint so sandbox.py passes explicit argv (e.g. ["python3", ...])
# without invoking a shell wrapper.
ENTRYPOINT []
CMD ["python3", "--version"]
