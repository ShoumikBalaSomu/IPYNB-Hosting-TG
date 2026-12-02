#!/usr/bin/env bash
set -euo pipefail

# Bootstrap an always-on Oracle Cloud Always Free VM (ARM A1.Flex or AMD E2.1.Micro)
# as a 24/7 federated IPYNB Hosting Server worker node with systemd isolation,
# resource caps, and automatic heartbeat registration.
#
# Supports Ubuntu/Debian (apt-get) and Oracle Linux / Fedora / RHEL (dnf).
# Zero secrets are embedded: copy/populate /etc/ipynb-worker/worker.env before
# starting the service, or pass CONTROL_PLANE_URL + FEDERATION_TOKEN via env.

SCRIPT_NAME="$(basename "$0")"
INSTALL_DIR="/opt/ipynb-hosting-server"
ENV_DIR="/etc/ipynb-worker"
ENV_FILE="${ENV_DIR}/worker.env"
SERVICE_USER="ipynb"
REPO_URL=""
BRANCH="main"
NODE_NAME_ARG="$(hostname -s 2>/dev/null || echo oracle-vm-1)"
NODE_REGION_ARG="oracle-always-free"
NODE_MAX_BOTS_ARG="16"
ENABLE_CONTAINER_SANDBOX=0
DRY_RUN=0

usage() {
  cat <<EOF
Usage: sudo ${SCRIPT_NAME} --repo-url <GIT_URL> [OPTIONS]

Provision an Oracle Cloud Always Free VM as a 24/7 federated worker node.

Options:
  --repo-url URL          Git repository URL to clone/update (required unless already cloned)
  --branch NAME           Git branch to track (default: main)
  --install-dir PATH      Installation directory (default: /opt/ipynb-hosting-server)
  --node-name NAME        Worker node name (default: host short name)
  --region NAME           Worker region label (default: oracle-always-free)
  --max-bots N            Max concurrent bots on this node (default: 16)
  --with-podman           Install Podman for container-level bot isolation
  --dry-run               Print provisioning steps without modifying host
  -h, --help              Show this help message
EOF
}

log_info() {
  printf '[oracle-bootstrap] %s\n' "$*"
}

log_err() {
  printf '[oracle-bootstrap] ERROR: %s\n' "$*" >&2
}

run_cmd() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo-url)
      [[ $# -ge 2 ]] || { log_err "--repo-url requires a value"; exit 2; }
      REPO_URL="$2"
      shift 2
      ;;
    --branch)
      [[ $# -ge 2 ]] || { log_err "--branch requires a value"; exit 2; }
      BRANCH="$2"
      shift 2
      ;;
    --install-dir)
      [[ $# -ge 2 ]] || { log_err "--install-dir requires a value"; exit 2; }
      INSTALL_DIR="$2"
      shift 2
      ;;
    --node-name)
      [[ $# -ge 2 ]] || { log_err "--node-name requires a value"; exit 2; }
      NODE_NAME_ARG="$2"
      shift 2
      ;;
    --region)
      [[ $# -ge 2 ]] || { log_err "--region requires a value"; exit 2; }
      NODE_REGION_ARG="$2"
      shift 2
      ;;
    --max-bots)
      [[ $# -ge 2 ]] || { log_err "--max-bots requires a value"; exit 2; }
      NODE_MAX_BOTS_ARG="$2"
      shift 2
      ;;
    --with-podman)
      ENABLE_CONTAINER_SANDBOX=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      log_err "Unknown option: $1"
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$DRY_RUN" -eq 0 ]] && [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  log_err "Run as root (sudo) so systemd unit and /etc/ipynb-worker can be configured."
  exit 1
fi

install_os_packages() {
  if command -v dnf >/dev/null 2>&1; then
    log_info "Detected dnf-based OS (Oracle Linux / Fedora / RHEL)."
    run_cmd dnf install -y python3 python3-pip git curl ca-certificates
    if [[ "$ENABLE_CONTAINER_SANDBOX" -eq 1 ]]; then
      run_cmd dnf install -y podman
    fi
  elif command -v apt-get >/dev/null 2>&1; then
    log_info "Detected apt-based OS (Ubuntu / Debian)."
    run_cmd apt-get update
    run_cmd apt-get install -y --no-install-recommends python3 python3-venv python3-pip git curl ca-certificates
    if [[ "$ENABLE_CONTAINER_SANDBOX" -eq 1 ]]; then
      run_cmd apt-get install -y --no-install-recommends podman
    fi
  else
    log_err "Unsupported package manager (expected dnf or apt-get)."
    exit 1
  fi
}

ensure_service_user() {
  if id -u "$SERVICE_USER" >/dev/null 2>&1; then
    log_info "Service user '${SERVICE_USER}' already exists."
  else
    log_info "Creating unprivileged service user '${SERVICE_USER}'..."
    run_cmd useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
  fi
}

sync_repository() {
  if [[ -d "${INSTALL_DIR}/.git" ]]; then
    log_info "Updating existing checkout in ${INSTALL_DIR}..."
    run_cmd git -C "$INSTALL_DIR" fetch origin "$BRANCH"
    run_cmd git -C "$INSTALL_DIR" checkout "$BRANCH"
    run_cmd git -C "$INSTALL_DIR" pull --ff-only origin "$BRANCH"
  else
    if [[ -z "$REPO_URL" ]]; then
      log_err "${INSTALL_DIR} is not a git checkout and --repo-url was not provided."
      exit 1
    fi
    log_info "Cloning repository into ${INSTALL_DIR}..."
    run_cmd mkdir -p "$(dirname "$INSTALL_DIR")"
    run_cmd git clone --branch "$BRANCH" --depth 1 "$REPO_URL" "$INSTALL_DIR"
  fi
}

setup_python_venv() {
  local venv_dir="${INSTALL_DIR}/.venv"
  log_info "Creating/updating worker Python virtual environment at ${venv_dir}..."
  run_cmd python3 -m venv "$venv_dir"
  run_cmd "${venv_dir}/bin/pip" install --upgrade pip
  run_cmd "${venv_dir}/bin/pip" install -r "${INSTALL_DIR}/backend/requirements.txt" -r "${INSTALL_DIR}/worker/requirements.txt"
  run_cmd mkdir -p "${INSTALL_DIR}/workspaces" "${INSTALL_DIR}/data"
  run_cmd chown -R "${SERVICE_USER}:${SERVICE_USER}" "$INSTALL_DIR"
}

write_env_template() {
  run_cmd mkdir -p "$ENV_DIR"
  run_cmd chmod 0750 "$ENV_DIR"

  if [[ -f "$ENV_FILE" ]]; then
    log_info "Preserving existing ${ENV_FILE}."
    return 0
  fi

  local sandbox_mode="subprocess"
  if [[ "$ENABLE_CONTAINER_SANDBOX" -eq 1 ]]; then
    sandbox_mode="podman"
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log_info "[dry-run] Would write template ${ENV_FILE} (mode 0640)."
    return 0
  fi

  cat > "$ENV_FILE" <<EOF
# Oracle Always Free Federated Worker Configuration (mode 0600, never commit)
APP_ENV=production
CONTROL_PLANE_URL=${CONTROL_PLANE_URL:-https://REPLACE_WITH_CONTROL_PLANE_URL}
FEDERATION_TOKEN=${FEDERATION_TOKEN:-REPLACE_WITH_FEDERATION_TOKEN}
NODE_NAME=${NODE_NAME_ARG}
NODE_REGION=${NODE_REGION_ARG}
NODE_PROVIDER=oracle-always-free
NODE_MAX_BOTS=${NODE_MAX_BOTS_ARG}
NODE_HEALTH_PORT=8080
NODE_HEARTBEAT_INTERVAL_SECONDS=5
NODE_POLL_INTERVAL_SECONDS=2
SANDBOX_MODE=${sandbox_mode}
SANDBOX_MAX_MEMORY_MB=1024
SANDBOX_MAX_PIDS=64
WORKSPACES_DIR=${INSTALL_DIR}/workspaces
EOF
  chown "root:${SERVICE_USER}" "$ENV_FILE"
  chmod 0640 "$ENV_FILE"
}

install_systemd_unit() {
  local unit_src="${INSTALL_DIR}/infra/free-tier/systemd/ipynb-worker.service"
  local unit_dst="/etc/systemd/system/ipynb-worker.service"
  log_info "Installing systemd service -> ${unit_dst}"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '[dry-run] install -m 0644 %q %q\n' "$unit_src" "$unit_dst"
    printf '[dry-run] systemctl daemon-reload && systemctl enable ipynb-worker.service\n'
    return 0
  fi

  install -m 0644 "$unit_src" "$unit_dst"
  if [[ "$INSTALL_DIR" != "/opt/ipynb-hosting-server" ]]; then
    sed -i "s|/opt/ipynb-hosting-server|${INSTALL_DIR}|g" "$unit_dst"
  fi
  systemctl daemon-reload
  systemctl enable ipynb-worker.service

  if grep -q "REPLACE_WITH_" "$ENV_FILE"; then
    log_info "Populate CONTROL_PLANE_URL and FEDERATION_TOKEN in ${ENV_FILE}, then run:"
    log_info "  sudo systemctl start ipynb-worker.service"
  else
    systemctl restart ipynb-worker.service
    systemctl status --no-pager ipynb-worker.service || true
  fi
}

install_os_packages
ensure_service_user
sync_repository
setup_python_venv
write_env_template
install_systemd_unit

log_info "Bootstrap complete."
