# Security Architecture & Threat Model — IPYNB Hosting Server

This document describes the implemented security controls, cryptographic specifications, execution sandbox boundaries, and STRIDE threat model for **IPYNB Hosting Server**.

---

## 1. Security Control Surface (`backend/app/security/`)

| Module | Purpose | Key Standards / Primitives |
| --- | --- | --- |
| [`password.py`](backend/app/security/password.py) | Password hashing & policy enforcement | Argon2id (`time_cost=3`, `memory_cost=65536` KiB, `parallelism=2`, `hash_len=32`, `salt_len=16`) via `argon2-cffi` |
| [`jwt_auth.py`](backend/app/security/jwt_auth.py) | Short-lived JWT auth, HttpOnly cookies, RBAC, token revocation | `PyJWT` (`HS256`/`HS384`/`HS512` allowlist, strict `exp`/`iat`/`nbf`/`iss`/`aud`), `InMemoryTokenBlocklist` + DB revocation hook, roles `admin` > `operator` > `viewer` |
| [`totp.py`](backend/app/security/totp.py) | Optional TOTP 2FA & single-use backup codes | 160-bit Base32 RFC 6238 secrets (`pyotp`), SVG QR rendering (`qrcode`), timestep replay protection, Argon2id-hashed recovery codes |
| [`csrf.py`](backend/app/security/csrf.py) | CSRF protection on state-changing requests | Signed Double-Submit Cookie (`ipynb_csrf_token` + `X-CSRF-Token` HMAC-SHA256 verification), safe-method exemption, non-cookie Bearer/federation exemption |
| [`vault.py`](backend/app/security/vault.py) | Secrets vault for per-bot env vars, TOTP seeds, webhook URLs | AES-256-GCM (`cryptography.AESGCM`), HKDF-SHA256 / PBKDF2-HMAC-SHA256, 16-byte salt, unique 96-bit IV, AAD bound to `bot_id:key_name`, master-key rotation, `sk-...xxxx` masking |
| [`nb_validator.py`](backend/app/security/nb_validator.py) | Upload validation & filename sanitization | Max upload size (10 MiB default), iterative O(N) JSON nesting depth check (`<= 32`), cell cap (`<= 500`), `nbformat` v4/v5 schema check, traversal/null-byte/reserved-name blocking |
| [`ast_scanner.py`](backend/app/security/ast_scanner.py) | Pre-run static AST safety scanner | Severity-ranked findings (`critical`, `high`, `medium`, `low`, `info`) for shell exec, `eval`/`exec`, `ctypes`, raw sockets, `pickle`/`marshal`/`yaml.load`, sensitive paths, bulk env exfil, and `%pip`/`!pip` injection |
| [`ssrf.py`](backend/app/security/ssrf.py) | Outbound URL SSRF firewall (Git import & webhooks) | Scheme allowlist (`https://` default, `http://` opt-in), credential-in-URL rejection, obfuscated IP blocking, post-DNS IP filtering (`127.0.0.0/8`, RFC1918, `169.254.0.0/16`, `100.64.0.0/10`, `::1`, IPv6 ULA `fc00::/7`, IPv4-mapped IPv6), redirect re-validation |
| [`sandbox.py`](backend/app/security/sandbox.py) | Subprocess & container runtime isolation | `resource.setrlimit` (`RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_NOFILE`, `RLIMIT_NPROC`, `RLIMIT_CORE=0`), `os.setsid()` process group isolation, `realpath` directory jail, stripped env, hardened Docker/Podman argv builder |
| [`headers.py`](backend/app/security/headers.py) | HTTP security headers & strict CORS | Pure ASGI middleware (`CSP`, `HSTS`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `COOP`), wildcard+credentials CORS blocker |
| [`rate_limit.py`](backend/app/security/rate_limit.py) | Sliding-window request throttling | Thread-safe per-scope sliding window (`429 Too Many Requests` + `Retry-After` + `X-RateLimit-*`) |
| [`audit.py`](backend/app/security/audit.py) | Tamper-evident audit trail | Append-only SHA-256 hash chain (`SHA256(prev_hash + canonical_event_json)`) with full chain integrity verification |

---

## 2. STRIDE Threat Model & Mitigations

| STRIDE Category | Concrete Threat | Control & Implementation | Residual Risk / Operational Requirement |
| --- | --- | --- | --- |
| **Spoofing** | Password brute-force, forged JWTs (`alg=none`), stolen session replay, TOTP code reuse | Argon2id hashing (`memory_cost=65536`, `time_cost=3`), strict `HS256` signature & claim verification (`exp`, `iss`, `aud`, `token_type`), sliding-window login rate limits, `jti` revocation blocklist, TOTP timestep replay rejection, single-use Argon2id backup codes | Operators must configure a strong `JWT_SECRET` (`>= 32` chars) in `.env` and enable `COOKIE_SECURE=true` behind TLS |
| **Tampering** | Malicious `.ipynb` path traversal (`../../`), JSON bombs, ciphertext/AAD swapping across bots, audit log alteration, CSRF state mutation | `sanitize_filename` blocks `../`, `\`, `\x00`, dotfiles, and Windows reserved names; `check_json_depth` prevents parser stack exhaustion; AES-256-GCM AAD binds ciphertexts strictly to `bot_id:key_name`; SHA-256 hash-chained `AuditChain` detects edits/deletions; signed double-submit CSRF tokens protect mutating browser routes | Database backups and host filesystem ACLs must still restrict direct write access to the SQLite/Postgres volume |
| **Repudiation** | Disputed bot starts/stops, force kills, env var edits, or master-key rotations | Every auth, lifecycle, vault, and admin event is recorded with `actor`, `actor_role`, `timestamp`, `ip_address`, `prev_hash`, and `event_hash` via `AuditChain` | External log shipping to immutable WORM/object storage is recommended for multi-host forensics |
| **Information Disclosure** | Host secret leakage (`JWT_SECRET`, `MASTER_KEY`, `DATABASE_URL`) into bot processes, plaintext env var exposure in UI/API, core-dump secret leaks | `build_sanitized_env` strips host env completely and blocks `LD_PRELOAD`/`PYTHONPATH`; `SecretVault` decrypts env vars only in-memory at launch and returns `sk-...xxxx` previews (`mask_secret`); `RLIMIT_CORE=(0, 0)` disables core dumps; `resolve_jailed_path` blocks symlink escapes | Multi-tenant untrusted workloads on the same host should enable `SANDBOX_MODE=docker` or `podman` instead of local `subprocess` |
| **Denial of Service** | Oversized `.ipynb` uploads, deeply nested JSON bombs, fork bombs, memory/disk exhaustion inside bots, auth flooding | `validate_notebook_bytes` caps payload bytes (`10 MiB`), JSON depth (`32`), cell count (`500`), and cell source size; `SandboxLimits` enforces `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_NOFILE`, `RLIMIT_NPROC`; container CLI adds `--pids-limit`, `--memory`, `--cpus`; `RateLimitMiddleware` throttles login/upload routes | On shared host dev UIDs, `RLIMIT_NPROC` counts per-UID processes; production multi-bot hosts should run containers (`--pids-limit`) or dedicated OS UIDs |
| **Elevation of Privilege** | Viewer executing admin/operator actions, malicious notebooks spawning shells/`ctypes`/container escapes, SSRF to cloud IMDS (`169.254.169.254`) or internal Redis/DB | RBAC dependencies (`require_roles`, `require_min_role`) enforce `viewer` < `operator` < `admin`; `ast_scanner` flags dangerous APIs and `%pip`/`!pip` injection before run; container runner enforces `--user 65532:65532 --cap-drop=ALL --security-opt=no-new-privileges --read-only --tmpfs /tmp:rw,noexec,nosuid` + optional `--network=none`; `ssrf.py` blocks private/link-local/ULA/metadata targets after DNS lookup | AST scanning is advisory and cannot stop every dynamic Python obfuscation technique; container + network isolation is the primary boundary for untrusted code |

---

## 3. Cryptographic Specifications

### 3.1 Secrets Vault (`SecretVault`)
- **Cipher**: AES-256-GCM (`cryptography.hazmat.primitives.ciphers.aead.AESGCM`, 128-bit GCM authentication tag).
- **Per-Record Key Derivation**:
  - Fresh 128-bit (`16` bytes) cryptographic salt per encryption (`os.urandom(16)`).
  - Default KDF: **HKDF-SHA256** (`info = b"ipynb-vault-v1|" + aad`) deriving a unique 256-bit Data Encryption Key (DEK) per secret record.
  - Optional passphrase stretching mode (`kdf="pbkdf2"`): **PBKDF2-HMAC-SHA256** (`>= 100,000`, default `600,000` iterations) chained with HKDF-SHA256.
- **IV / Nonce**: Fresh 96-bit (`12` bytes) CSPRNG nonce (`os.urandom(12)`) per encryption; never reused.
- **Associated Authenticated Data (AAD)**: UTF-8 encoding of `"{bot_id}:{key_name}"`. Both `bot_id` (no `:`, whitespace, or `\x00`) and `key_name` (`^[A-Za-z_][A-Za-z0-9_]{0,127}$`, excluding process-injection names like `LD_PRELOAD`/`PYTHONPATH`) are validated before encryption/decryption so a ciphertext cannot be transplanted across bots or keys.
- **Envelope Format**: `v1:<urlsafe_b64(salt)>:<urlsafe_b64(nonce)>:<urlsafe_b64(ciphertext_and_tag)>`.
- **Master Key Rotation**: `SecretVault.rotate_master_key(records, new_master_key)` decrypts with the old key, authenticates the original AAD, and re-encrypts each record under a fresh salt, nonce, and the new master key.

### 3.2 Authentication & Integrity
- **Passwords**: Argon2id (`type=Type.ID`, `memory_cost=65536` KiB, `time_cost=3`, `parallelism=2`).
- **JWTs**: HMAC-SHA256 (`HS256` default), mandatory claims (`sub`, `role`, `jti`, `token_type`, `iat`, `nbf`, `exp`, `iss`, `aud`), short access TTL (default 15–30 minutes), `alg=none` and token-type confusion explicitly rejected.
- **Audit Log**: Canonical JSON (`sort_keys=True, separators=(",", ":")`) prefixed with `prev_hash` (`0 * 64` at genesis) hashed with SHA-256.

---

## 4. Sandbox & Execution Architecture

1. **Pre-Run Validation**:
   - Uploaded `.ipynb` bytes pass `validate_notebook_bytes()` (UTF-8, size limit, O(N) nesting depth check, cell caps, `nbformat` v4/v5 schema check) and `sanitize_filename()`.
   - Git URL imports and outgoing webhooks pass `validate_git_url()` / `validate_webhook_url()` before any network socket opens (DNS resolution verified against RFC1918, loopback, link-local, metadata, CGNAT, and IPv6 ULA ranges).
   - Code cells pass `scan_notebook()` which safely strips/inspects Jupyter `%pip`/`!pip` magics without a shell and emits a non-blocking, severity-ranked `ASTScanReport`.
2. **Subprocess Isolation Mode (`SANDBOX_MODE=subprocess`)**:
   - Per-bot isolated virtualenv and working directory under `workspaces/<bot_id>/`, enforced via `resolve_jailed_path()` (`os.path.realpath` boundary check blocking `../` and symlink escapes).
   - Child environment constructed cleanly by `build_sanitized_env()` (no host secrets inherited).
   - `preexec_fn` applies `os.setsid()` (process-group isolation for zero-zombie reaping via `killpg`) and `resource.setrlimit` (`RLIMIT_CORE=0`, `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_CPU`, `RLIMIT_NOFILE`).
3. **Hardened Container Mode (`SANDBOX_MODE=docker` or `podman`)**:
   - `build_container_command()` builds an argv-only command (no shell) enforcing:
     - `--user 65532:65532` (non-root)
     - `--cap-drop=ALL`
     - `--security-opt=no-new-privileges`
     - `--read-only` root filesystem + `--tmpfs /tmp:rw,noexec,nosuid`
     - `--pids-limit`, `--memory`, `--cpus`
     - Optional `--network=none` egress isolation toggle.

---

## 5. Verification Guide

Run all security tests, static security analysis, and secret scanning from the repository root:

```bash
# 1. Security unit & adversarial test suite
.venv/bin/pytest tests/security/ -v

# 2. Bandit static security scan across backend and worker
.venv/bin/bandit -r backend worker

# 3. Repository secret & credential file scan
.venv/bin/python scripts/secret_scan.py
```
