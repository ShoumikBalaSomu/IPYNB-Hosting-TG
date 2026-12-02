#!/usr/bin/env bash
set -euo pipefail

# Persist runtime DB/workspaces in /data if Hugging Face persistent storage is
# attached and writable by UID 1000; otherwise fall back to /tmp/ipynb_data.
if [ -n "${IPYNB_STORAGE_ROOT:-}" ]; then
  STORAGE_ROOT="$IPYNB_STORAGE_ROOT"
elif [ -d /data ] && [ -w /data ]; then
  STORAGE_ROOT="/data"
else
  STORAGE_ROOT="/tmp/ipynb_data"
fi

mkdir -p "$STORAGE_ROOT"
chmod 700 "$STORAGE_ROOT" 2>/dev/null || true

export DATA_DIR="${DATA_DIR:-${STORAGE_ROOT}/data}"
export WORKSPACES_DIR="${WORKSPACES_DIR:-${STORAGE_ROOT}/workspaces}"
mkdir -p "$DATA_DIR" "$WORKSPACES_DIR"

if [ -z "${DATABASE_URL:-}" ]; then
  export DATABASE_URL="sqlite+aiosqlite:///${DATA_DIR}/ipynb_host.db"
fi

# Generate and persist runtime secrets under $STORAGE_ROOT/.runtime_secrets (chmod 600)
# ONLY when not already provided via Hugging Face Space Secrets so a fresh Space
# boots immediately while keeping zero hardcoded credentials in source.
SECRETS_FILE="${STORAGE_ROOT}/.runtime_secrets"
if [ -z "${JWT_SECRET:-}" ] || [ -z "${MASTER_KEY:-}" ] || [ -z "${FEDERATION_TOKEN:-}" ]; then
  python3 - "$SECRETS_FILE" <<'PY'
import os
import secrets
import sys
from pathlib import Path

secrets_path = Path(sys.argv[1])
existing: dict[str, str] = {}
if secrets_path.is_file():
    for raw in secrets_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip("'").strip('"')
        if k in {"JWT_SECRET", "MASTER_KEY", "FEDERATION_TOKEN"} and v:
            existing[k] = v

targets = (
    ("JWT_SECRET", 48, 32),
    ("MASTER_KEY", 48, 32),
    ("FEDERATION_TOKEN", 36, 24),
)
resolved: dict[str, str] = {}
changed = False
for key, nbytes, min_len in targets:
    env_val = os.environ.get(key, "").strip()
    if len(env_val) >= min_len:
        resolved[key] = env_val
    elif len(existing.get(key, "")) >= min_len:
        resolved[key] = existing[key]
    else:
        resolved[key] = secrets.token_urlsafe(nbytes)
        changed = True
        print(
            f"[hf-entrypoint] Generated runtime {key} in {secrets_path} "
            "(configure HF Space Secrets for permanent persistence across rebuilds).",
            file=sys.stderr,
        )

if changed or not secrets_path.exists():
    secrets_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(secrets_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        for key, _, _ in targets:
            if not os.environ.get(key, "").strip():
                fh.write(f"{key}={resolved[key]}\n")
    os.chmod(secrets_path, 0o600)
PY

  if [ -f "$SECRETS_FILE" ]; then
    while IFS='=' read -r skey sval; do
      case "$skey" in
        JWT_SECRET) [ -z "${JWT_SECRET:-}" ] && export JWT_SECRET="$sval" ;;
        MASTER_KEY) [ -z "${MASTER_KEY:-}" ] && export MASTER_KEY="$sval" ;;
        FEDERATION_TOKEN) [ -z "${FEDERATION_TOKEN:-}" ] && export FEDERATION_TOKEN="$sval" ;;
      esac
    done < "$SECRETS_FILE"
  fi
fi

# Ensure WebSocket CSWSH origin checks allow the Hugging Face Space origin
if [ -n "${SPACE_HOST:-}" ]; then
  SPACE_ORIGIN="https://${SPACE_HOST}"
  if [ -z "${CORS_ORIGINS:-}" ]; then
    export CORS_ORIGINS="${SPACE_ORIGIN}"
  elif [[ "${CORS_ORIGINS}" != \[* ]]; then
    if ! printf '%s' "$CORS_ORIGINS" | tr ',' '\n' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | grep -Fxq "$SPACE_ORIGIN"; then
      export CORS_ORIGINS="${CORS_ORIGINS},${SPACE_ORIGIN}"
    fi
  fi
elif [ -z "${CORS_ORIGINS:-}" ]; then
  export CORS_ORIGINS="http://127.0.0.1:${PORT:-7860},http://localhost:${PORT:-7860}"
fi

export APP_ENV="${APP_ENV:-production}"
export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-7860}"
export SERVE_STATIC_DIR="${SERVE_STATIC_DIR:-/app/frontend_dist}"
export ALLOW_EMBED_ORIGINS="${ALLOW_EMBED_ORIGINS:-https://huggingface.co}"
export TRUST_PROXY="${TRUST_PROXY:-true}"
export COOKIE_SECURE="${COOKIE_SECURE:-true}"
export COOKIE_SAMESITE="${COOKIE_SAMESITE:-none}"
export ENABLE_HSTS="${ENABLE_HSTS:-true}"

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

exec uvicorn backend.app.main:app \
  --host "$HOST" \
  --port "$PORT" \
  --proxy-headers \
  --forwarded-allow-ips='*'
