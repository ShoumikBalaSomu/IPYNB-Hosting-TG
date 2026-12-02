#!/usr/bin/env python3
"""Static secret and credential-file scanner for IPYNB Hosting Server.

Designed to run with Python 3 stdlib only so CI, git pre-push scripts, and
offline handoff verification can execute it without installing dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
    ".vite",
    ".agents",
    "workspaces",
    "data",
}

FORBIDDEN_FILENAMES = {
    ".env",
    ".dev.vars",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
}

FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx")

# Matches ".env.local", ".env.production", etc., while keeping ".env.example".
ENV_VARIANT_RE = re.compile(r"^\.env\..+$")

PLACEHOLDER_TOKENS = (
    "example",
    "placeholder",
    "changeme",
    "change-me",
    "change_me",
    "replace",
    "your-",
    "your_",
    "dummy",
    "test-",
    "test_",
    "mock-",
    "mock_",
    "sample",
    "ephemeral",
    "user:password",
    "user:pass",
    "user:token",
    ":password@",
    "@host",
    "<",
    "${",
    "xxxx",
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    severity: str
    snippet: str


SECRET_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("private-key-header", "critical", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("aws-access-key", "critical", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", "critical", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b")),
    ("github-fine-grained-pat", "critical", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("gitlab-pat", "critical", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("slack-token", "critical", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    (
        "slack-webhook",
        "high",
        re.compile(r"https://hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]{12,}"),
    ),
    (
        "discord-webhook",
        "high",
        re.compile(r"https://discord(?:app)?\.com/api/webhooks/\d{17,}/[A-Za-z0-9_-]{20,}"),
    ),
    ("telegram-bot-token", "critical", re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b")),
    ("google-api-key", "high", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("stripe-live-key", "critical", re.compile(r"\bsk_live_[0-9a-zA-Z]{24,}\b")),
    ("llm-api-key", "critical", re.compile(r"\bsk-(?:proj|ant)-[A-Za-z0-9_-]{20,}\b")),
    ("credential-in-url", "high", re.compile(r"https?://[^/\s:@\"']+:[^/\s@\"']+@[^\s\"']+")),
    (
        "hardcoded-secret-assignment",
        "high",
        re.compile(
            r"""\b(?:JWT_SECRET|MASTER_KEY|FEDERATION_TOKEN|DATABASE_URL|REDIS_URL|BOOTSTRAP_ADMIN_PASSWORD)\s*[:=]\s*['"]?([^\s'"#]{16,})['"]?"""
        ),
    ),
)


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _is_placeholder(text: str) -> bool:
    lowered = text.lower().strip()
    if any(tok in lowered for tok in PLACEHOLDER_TOKENS):
        return True
    if lowered.startswith(("os.", "settings.", "getenv", "field(", "${", "$")):
        return True
    # Allow localhost / dev defaults explicitly documented with "postgres:postgres" or "dev-"
    if "localhost" in lowered or "127.0.0.1" in lowered or "@postgres:" in lowered or "@db:" in lowered:
        if "postgres:postgres" in lowered or "changeme" in lowered or "dev" in lowered:
            return True
    return False


def _is_benign_db_or_redis_url(line: str, matched_val: str) -> bool:
    """Allow local SQLite paths and unauthenticated internal service URLs."""
    upper_line = line.upper()
    if "DATABASE_URL" not in upper_line and "REDIS_URL" not in upper_line:
        return False
    lowered = matched_val.lower()
    if lowered.startswith("sqlite"):
        return True
    if "@" not in lowered:
        return True
    return False


def _git_files(root: Path, staged: bool) -> list[Path] | None:
    try:
        inside = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            check=False,
        )
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return None
        if staged:
            cmd = ["git", "-C", str(root), "diff", "--cached", "--name-only", "--diff-filter=ACM", "-z"]
        else:
            cmd = ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"]
        res = subprocess.run(cmd, capture_output=True, check=False)
        if res.returncode != 0:
            return None
        rel_paths = [p.decode("utf-8", errors="replace") for p in res.stdout.split(b"\x00") if p]
        return [root / p for p in rel_paths]
    except OSError:
        return None


def _walk_files(root: Path, skip_dirs: set[str]) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _check_forbidden_filename(rel_path: str) -> Finding | None:
    name = Path(rel_path).name
    if name in FORBIDDEN_FILENAMES:
        return Finding(rel_path, 0, "forbidden-secret-file", "critical", f"Forbidden secret file present: {name}")
    if ENV_VARIANT_RE.match(name) and name != ".env.example":
        return Finding(rel_path, 0, "forbidden-env-file", "critical", f"Forbidden env file present: {name}")
    if name.endswith(FORBIDDEN_SUFFIXES) and "fixtures" not in Path(rel_path).parts:
        return Finding(rel_path, 0, "forbidden-key-file", "high", f"Forbidden key/certificate file present: {name}")
    return None


def _redact(line: str, match: re.Match[str]) -> str:
    raw = match.group(0)
    if len(raw) > 12:
        masked = f"{raw[:6]}...{raw[-4:]}"
    else:
        masked = "***"
    return line.replace(raw, masked).strip()[:160]


def scan_paths(
    root: Path,
    *,
    staged: bool = False,
    all_files: bool = False,
    extra_excludes: set[str] | None = None,
) -> tuple[list[Finding], int]:
    root = root.resolve()
    skip_dirs = set(DEFAULT_SKIP_DIRS)
    if extra_excludes:
        skip_dirs |= extra_excludes

    files: list[Path] | None = None
    if not all_files:
        files = _git_files(root, staged=staged)
    if files is None:
        files = list(_walk_files(root, skip_dirs))

    # Also verify no forbidden files are tracked in git index even if ignored rules changed.
    findings: list[Finding] = []
    if not all_files and not staged:
        try:
            tracked = subprocess.run(
                ["git", "-C", str(root), "ls-files", "-z"],
                capture_output=True,
                check=False,
            )
            if tracked.returncode == 0:
                for raw_p in tracked.stdout.split(b"\x00"):
                    if not raw_p:
                        continue
                    rel = raw_p.decode("utf-8", errors="replace")
                    f = _check_forbidden_filename(rel)
                    if f:
                        findings.append(f)
        except OSError:
            pass

    scanned_count = 0
    seen_paths: set[Path] = set()
    for path in files:
        if path in seen_paths or not path.is_file():
            continue
        seen_paths.add(path)
        try:
            rel = str(path.relative_to(root))
        except ValueError:
            rel = str(path)

        if any(part in skip_dirs for part in Path(rel).parts):
            continue

        # Never flag the scanner's own regex definitions.
        if rel == "scripts/secret_scan.py":
            scanned_count += 1
            continue

        file_finding = _check_forbidden_filename(rel)
        if file_finding and file_finding not in findings:
            findings.append(file_finding)

        try:
            raw_bytes = path.read_bytes()
        except OSError:
            continue
        if _is_binary(raw_bytes):
            continue

        scanned_count += 1
        text = raw_bytes.decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if "secret-scan: ignore" in line or "nosec" in line:
                continue
            for rule, severity, pattern in SECRET_PATTERNS:
                for m in pattern.finditer(line):
                    matched_val = m.group(1) if m.lastindex else m.group(0)
                    if rule in {"credential-in-url", "hardcoded-secret-assignment"}:
                        if _is_placeholder(line) or _is_placeholder(matched_val):
                            continue
                        if rule == "hardcoded-secret-assignment" and _is_benign_db_or_redis_url(line, matched_val):
                            continue
                        if line.lstrip().startswith(("#", "//")) and "e.g." in line.lower():
                            continue
                        # Allow synthetic test strings inside test suites unless matching real provider key prefixes.
                        if rel.startswith("tests/") and (
                            "test" in matched_val.lower() or "fixture" in matched_val.lower()
                        ):
                            continue
                    findings.append(Finding(rel, lineno, rule, severity, _redact(line, m)))

    return findings, scanned_count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan repository or packaged directory for exposed secrets and forbidden credential files."
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Root directory to scan (default: current working directory).",
    )
    parser.add_argument("--staged", action="store_true", help="Scan only git staged files.")
    parser.add_argument(
        "--all-files",
        action="store_true",
        help="Walk all non-build files directly instead of querying git (ideal for extracted zip trees).",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Additional directory name to exclude (repeatable).",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    parser.add_argument("--quiet", action="store_true", help="Suppress summary when clean.")
    args = parser.parse_args(argv)

    target = Path(args.path)
    if not target.exists():
        print(f"Error: path does not exist: {target}", file=sys.stderr)
        return 2

    findings, scanned = scan_paths(
        target,
        staged=args.staged,
        all_files=args.all_files,
        extra_excludes=set(args.exclude),
    )

    if args.json:
        print(
            json.dumps(
                {
                    "root": str(target.resolve()),
                    "scanned_files": scanned,
                    "finding_count": len(findings),
                    "findings": [asdict(f) for f in findings],
                },
                indent=2,
            )
        )
    elif findings:
        print(f"FAIL: {len(findings)} potential secret finding(s) across {scanned} scanned file(s):", file=sys.stderr)
        for item in findings:
            loc = f"{item.path}:{item.line}" if item.line else item.path
            print(f"  [{item.severity.upper()}] {item.rule} @ {loc} -> {item.snippet}", file=sys.stderr)
    elif not args.quiet:
        print(f"OK: 0 secrets found ({scanned} files scanned).")

    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
