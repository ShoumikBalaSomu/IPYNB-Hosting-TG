#!/usr/bin/env bash
set -euo pipefail

# Configure Git remotes (github, gitlab, bitbucket, sourceforge) without embedding
# tokens or passwords in repository configuration. Authentication is delegated to
# SSH keys or the user's configured Git credential helper.

SCRIPT_NAME="$(basename "$0")"
DRY_RUN=0
NON_INTERACTIVE=0
CREDENTIAL_HELPER=""

GITHUB_URL="${REMOTE_GITHUB_URL:-}"
GITLAB_URL="${REMOTE_GITLAB_URL:-}"
BITBUCKET_URL="${REMOTE_BITBUCKET_URL:-}"
SOURCEFORGE_URL="${REMOTE_SOURCEFORGE_URL:-}"

usage() {
  cat <<EOF
Usage: ${SCRIPT_NAME} [OPTIONS]

Configure multi-remote Git push targets (github, gitlab, bitbucket, sourceforge)
with zero embedded credentials.

Options:
  --github URL              Set URL for 'github' remote (or env REMOTE_GITHUB_URL)
  --gitlab URL              Set URL for 'gitlab' remote (or env REMOTE_GITLAB_URL)
  --bitbucket URL           Set URL for 'bitbucket' remote (or env REMOTE_BITBUCKET_URL)
  --sourceforge URL         Set URL for 'sourceforge' remote (or env REMOTE_SOURCEFORGE_URL)
  --credential-helper NAME  Set local git credential.helper (e.g. cache, libsecret, manager)
  --non-interactive         Do not prompt for missing remote URLs
  --dry-run                 Print git commands without modifying .git/config
  -h, --help                Show this help message

Examples:
  ${SCRIPT_NAME} \\
    --github https://github.com/ORG/REPO.git \\
    --gitlab https://gitlab.com/ORG/REPO.git \\
    --bitbucket https://bitbucket.org/ORG/REPO.git \\
    --sourceforge https://git.code.sf.net/p/PROJECT/code
EOF
}

log_info() {
  printf '[setup-remotes] %s\n' "$*"
}

log_warn() {
  printf '[setup-remotes] WARN: %s\n' "$*" >&2
}

log_err() {
  printf '[setup-remotes] ERROR: %s\n' "$*" >&2
}

redact_url() {
  printf '%s' "$1" | sed -E 's#(https?://)[^/@]+(:[^/@]+)?@#\1<REDACTED>@#g'
}

validate_remote_url() {
  local name="$1"
  local url="$2"

  if [[ "$url" =~ [[:space:]] ]]; then
    log_err "Remote '${name}' URL must not contain whitespace."
    return 1
  fi

  # Block embedded passwords/tokens in HTTP/SSH URLs (e.g. https://user:token@host).
  if [[ "$url" =~ ://[^/@]+:[^/@]+@ ]] || [[ "$url" =~ [\?\&](token|access_token|password|pat)= ]]; then
    log_err "Remote '${name}' URL contains embedded credentials. Use SSH or git credential helpers instead."
    return 1
  fi

  if [[ "$url" =~ ^http:// ]]; then
    log_err "Remote '${name}' uses insecure http://. Use https:// or ssh://."
    return 1
  fi

  if [[ ! "$url" =~ ^https:// ]] && [[ ! "$url" =~ ^ssh:// ]] && [[ ! "$url" =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:.+ ]]; then
    log_err "Remote '${name}' URL must start with https://, ssh://, or SCP-style user@host:path."
    return 1
  fi

  if [[ "$url" =~ ^https://[^/@]+@ ]]; then
    log_warn "Remote '${name}' includes a username in HTTPS URL; prefer omitting userinfo and using git credential.helper."
  fi

  return 0
}

run_git() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '[dry-run] git'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  git "$@"
}

configure_remote() {
  local name="$1"
  local url="$2"

  if [[ -z "$url" ]]; then
    return 0
  fi

  validate_remote_url "$name" "$url"

  if git remote get-url "$name" >/dev/null 2>&1; then
    log_info "Updating remote '${name}' -> $(redact_url "$url")"
    run_git remote set-url "$name" "$url"
  else
    log_info "Adding remote '${name}' -> $(redact_url "$url")"
    run_git remote add "$name" "$url"
  fi
}

prompt_if_empty() {
  local name="$1"
  local current_val="$2"
  local existing_url=""
  local input=""

  if [[ -n "$current_val" ]] || [[ "$NON_INTERACTIVE" -eq 1 ]] || [[ ! -t 0 ]]; then
    printf '%s' "$current_val"
    return 0
  fi

  if existing_url="$(git remote get-url "$name" 2>/dev/null || true)" && [[ -n "$existing_url" ]]; then
    printf 'Enter %s URL (current: %s, Enter to keep): ' "$name" "$(redact_url "$existing_url")" >&2
  else
    printf 'Enter %s URL (Enter to skip): ' "$name" >&2
  fi
  IFS= read -r input || true
  printf '%s' "$input"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --github)
      [[ $# -ge 2 ]] || { log_err "--github requires a URL"; exit 2; }
      GITHUB_URL="$2"
      shift 2
      ;;
    --gitlab)
      [[ $# -ge 2 ]] || { log_err "--gitlab requires a URL"; exit 2; }
      GITLAB_URL="$2"
      shift 2
      ;;
    --bitbucket)
      [[ $# -ge 2 ]] || { log_err "--bitbucket requires a URL"; exit 2; }
      BITBUCKET_URL="$2"
      shift 2
      ;;
    --sourceforge)
      [[ $# -ge 2 ]] || { log_err "--sourceforge requires a URL"; exit 2; }
      SOURCEFORGE_URL="$2"
      shift 2
      ;;
    --credential-helper)
      [[ $# -ge 2 ]] || { log_err "--credential-helper requires a value"; exit 2; }
      CREDENTIAL_HELPER="$2"
      shift 2
      ;;
    --non-interactive)
      NON_INTERACTIVE=1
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

if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  log_err "Must be run inside a Git repository."
  exit 1
fi

if [[ -n "$CREDENTIAL_HELPER" ]]; then
  if [[ "$CREDENTIAL_HELPER" == *$'\n'* ]]; then
    log_err "Invalid credential helper value."
    exit 2
  fi
  log_info "Configuring local git credential.helper='${CREDENTIAL_HELPER}'"
  run_git config --local credential.helper "$CREDENTIAL_HELPER"
fi

GITHUB_URL="$(prompt_if_empty "github" "$GITHUB_URL")"
GITLAB_URL="$(prompt_if_empty "gitlab" "$GITLAB_URL")"
BITBUCKET_URL="$(prompt_if_empty "bitbucket" "$BITBUCKET_URL")"
SOURCEFORGE_URL="$(prompt_if_empty "sourceforge" "$SOURCEFORGE_URL")"

configure_remote "github" "$GITHUB_URL"
configure_remote "gitlab" "$GITLAB_URL"
configure_remote "bitbucket" "$BITBUCKET_URL"
configure_remote "sourceforge" "$SOURCEFORGE_URL"

log_info "Configured remotes (credentials redacted):"
git remote -v | sed -E 's#(https?://)[^/@]+(:[^/@]+)?@#\1<REDACTED>@#g'
log_info "Verify auth without saving secrets: set 'git config --global credential.helper ...' or configure SSH keys."
