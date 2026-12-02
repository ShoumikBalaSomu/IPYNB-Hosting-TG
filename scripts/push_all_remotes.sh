#!/usr/bin/env bash
set -euo pipefail

# Push current (or specified) branch and tags to all configured multi-platform
# remotes (github, gitlab, bitbucket, sourceforge), aborting immediately if
# tracked files or the repository secret scanner detect leaked credentials.

SCRIPT_NAME="$(basename "$0")"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

BRANCH=""
PUSH_TAGS=1
DRY_RUN=0
ALLOW_DIRTY=0
REMOTES_CSV=""
DEFAULT_REMOTES=("github" "gitlab" "bitbucket" "sourceforge")

usage() {
  cat <<EOF
Usage: ${SCRIPT_NAME} [OPTIONS]

Run secret scan and push branch + tags to all configured remotes.

Options:
  --branch NAME       Branch to push (defaults to current HEAD branch)
  --remotes LIST      Comma-separated remote names (default: configured github,gitlab,bitbucket,sourceforge)
  --no-tags           Skip pushing git tags
  --allow-dirty       Allow pushing when working tree has uncommitted changes
  --dry-run           Run secret scan and validate remotes without pushing
  -h, --help          Show this help message
EOF
}

log_info() {
  printf '[push-all] %s\n' "$*"
}

log_err() {
  printf '[push-all] ERROR: %s\n' "$*" >&2
}

select_python() {
  if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    printf '%s\n' "${REPO_ROOT}/.venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    command -v python3
  elif command -v python >/dev/null 2>&1; then
    command -v python
  else
    return 1
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --branch)
      [[ $# -ge 2 ]] || { log_err "--branch requires a name"; exit 2; }
      BRANCH="$2"
      shift 2
      ;;
    --remotes)
      [[ $# -ge 2 ]] || { log_err "--remotes requires a comma-separated list"; exit 2; }
      REMOTES_CSV="$2"
      shift 2
      ;;
    --no-tags)
      PUSH_TAGS=0
      shift
      ;;
    --allow-dirty)
      ALLOW_DIRTY=1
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
      log_err "Unknown argument: $1"
      usage >&2
      exit 2
      ;;
  esac
done

cd "$REPO_ROOT"

if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  log_err "Not inside a Git repository."
  exit 1
fi

if [[ -z "$BRANCH" ]]; then
  BRANCH="$(git symbolic-ref --quiet --short HEAD || true)"
  if [[ -z "$BRANCH" ]]; then
    log_err "Detached HEAD detected; specify --branch NAME explicitly."
    exit 1
  fi
fi

if [[ "$ALLOW_DIRTY" -eq 0 ]] && [[ -n "$(git status --porcelain)" ]]; then
  log_err "Working tree has uncommitted changes. Commit/stash first or pass --allow-dirty."
  exit 1
fi

# Block tracked secret env files even before running the full scanner.
TRACKED_ENVS="$(git ls-files | grep -E '(^|/)\.env($|\.)' | grep -vE '(^|/)\.env\.example$' || true)"
if [[ -n "$TRACKED_ENVS" ]]; then
  log_err "Tracked .env file(s) detected in git index:"
  printf '%s\n' "$TRACKED_ENVS" >&2
  exit 1
fi

# Mandatory secret scan gate.
SCANNER="${REPO_ROOT}/scripts/secret_scan.py"
if [[ ! -f "$SCANNER" ]]; then
  log_err "Secret scanner missing at ${SCANNER}; aborting push for safety."
  exit 1
fi

PYTHON_BIN="$(select_python)" || { log_err "Python interpreter not found to run secret_scan.py."; exit 1; }
log_info "Running pre-push secret scan via ${PYTHON_BIN}..."
if ! "$PYTHON_BIN" "$SCANNER"; then
  log_err "Secret scan failed! Aborting push to all remotes."
  exit 1
fi

TARGET_REMOTES=()
if [[ -n "$REMOTES_CSV" ]]; then
  IFS=',' read -r -a TARGET_REMOTES <<< "$REMOTES_CSV"
else
  for candidate in "${DEFAULT_REMOTES[@]}"; do
    if git remote get-url "$candidate" >/dev/null 2>&1; then
      TARGET_REMOTES+=("$candidate")
    fi
  done
fi

if [[ "${#TARGET_REMOTES[@]}" -eq 0 ]]; then
  log_err "No target remotes configured. Run scripts/setup_multi_remotes.sh first."
  exit 1
fi

# Reject remotes that embed plaintext tokens/passwords in git config.
for remote in "${TARGET_REMOTES[@]}"; do
  url="$(git remote get-url "$remote" 2>/dev/null || true)"
  if [[ -z "$url" ]]; then
    log_err "Remote '${remote}' is not configured."
    exit 1
  fi
  if [[ "$url" =~ ://[^/@]+:[^/@]+@ ]] || [[ "$url" =~ [\?\&](token|access_token|password|pat)= ]]; then
    log_err "Remote '${remote}' has embedded credentials in .git/config. Reconfigure with scripts/setup_multi_remotes.sh."
    exit 1
  fi
done

FAILED_REMOTES=()
for remote in "${TARGET_REMOTES[@]}"; do
  log_info "Pushing branch '${BRANCH}' to '${remote}'..."
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '[dry-run] git push %q %q\n' "$remote" "$BRANCH"
    if [[ "$PUSH_TAGS" -eq 1 ]]; then
      printf '[dry-run] git push %q --tags\n' "$remote"
    fi
    continue
  fi

  if ! git push "$remote" "$BRANCH"; then
    log_err "Failed pushing branch '${BRANCH}' to '${remote}'."
    FAILED_REMOTES+=("${remote}(branch)")
    continue
  fi

  if [[ "$PUSH_TAGS" -eq 1 ]]; then
    log_info "Pushing tags to '${remote}'..."
    if ! git push "$remote" --tags; then
      log_err "Failed pushing tags to '${remote}'."
      FAILED_REMOTES+=("${remote}(tags)")
    fi
  fi
done

if [[ "${#FAILED_REMOTES[@]}" -gt 0 ]]; then
  log_err "Push failed for: ${FAILED_REMOTES[*]}"
  exit 1
fi

log_info "Successfully pushed '${BRANCH}' (tags=${PUSH_TAGS}) to: ${TARGET_REMOTES[*]}"
