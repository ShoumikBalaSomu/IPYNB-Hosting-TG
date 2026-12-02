#!/usr/bin/env python3
"""Clean handoff zip packager with pre-pack and post-extract secret verification."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.secret_scan import scan_paths  # noqa: E402

EXCLUDED_DIR_NAMES = frozenset(
    {
        ".git",
        ".agents",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".vite",
        ".mypy_cache",
        ".ruff_cache",
        "workspaces",
        "data",
        "dist",
        "build",
        "coverage",
        "htmlcov",
        ".vscode",
        ".idea",
    }
)

EXCLUDED_FILE_NAMES = frozenset(
    {
        ".env",
        ".dev.vars",
        ".DS_Store",
        "Thumbs.db",
        "ipynb-hosting-server-handoff.zip",
    }
)

EXCLUDED_SUFFIXES = (
    ".pyc",
    ".pyo",
    ".pyd",
    ".db",
    ".db-wal",
    ".db-shm",
    ".sqlite",
    ".sqlite3",
    ".log",
    ".zip",
    ".tsbuildinfo",
    ".swp",
    ".swo",
)


def _should_skip_dir(rel_parts: tuple[str, ...], dirname: str) -> bool:
    if dirname in EXCLUDED_DIR_NAMES or dirname.endswith(".egg-info"):
        return True
    # Explicitly exclude frontend/dist even if nested rules change
    if rel_parts == ("frontend",) and dirname in {"dist", ".vite", "node_modules"}:
        return True
    return False


def _should_skip_file(rel_path: Path) -> bool:
    name = rel_path.name
    if name in EXCLUDED_FILE_NAMES:
        return True
    if name.startswith(".env.") and name != ".env.example":
        return True
    if name.endswith(EXCLUDED_SUFFIXES):
        return True
    if name.endswith((".pem", ".key", ".cert", ".p12", ".pfx")) and "fixtures" not in rel_path.parts:
        return True
    return False


def collect_package_files(repo_root: Path, *, require_handoff: bool = True) -> list[Path]:
    """Collect clean repository files plus HANDOFF_REPORT.md for packaging."""
    repo_root = repo_root.resolve()
    handoff = repo_root / "HANDOFF_REPORT.md"
    if require_handoff and not handoff.is_file():
        raise FileNotFoundError(f"Required {handoff} is missing.")

    selected: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        current = Path(dirpath)
        rel_dir = current.relative_to(repo_root)
        rel_parts = () if str(rel_dir) == "." else rel_dir.parts

        dirnames[:] = sorted(d for d in dirnames if not _should_skip_dir(rel_parts, d))

        for fname in sorted(filenames):
            rel_file = (rel_dir / fname) if rel_parts else Path(fname)
            if _should_skip_file(rel_file):
                continue
            selected.append(current / fname)

    return sorted(set(selected))


def verify_zip_archive(zip_path: Path) -> tuple[int, str]:
    """Verify zip entries contain no forbidden directories/files and pass extracted secret scan."""
    forbidden_parts = {
        ".env",
        ".git",
        ".agents",
        "node_modules",
        ".venv",
        "__pycache__",
        ".pytest_cache",
    }

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        if "HANDOFF_REPORT.md" not in names:
            raise AssertionError("HANDOFF_REPORT.md is missing from archive.")
        for name in names:
            parts = Path(name).parts
            if any(p in forbidden_parts for p in parts):
                raise AssertionError(f"Forbidden path inside archive: {name}")
            if name.startswith("frontend/dist/"):
                raise AssertionError(f"Forbidden build artifact inside archive: {name}")
            if Path(name).name.startswith(".env") and Path(name).name != ".env.example":
                raise AssertionError(f"Forbidden env file inside archive: {name}")

        with tempfile.TemporaryDirectory(prefix="handoff-verify-") as tmpdir:
            zf.extractall(tmpdir)
            findings, scanned = scan_paths(Path(tmpdir), all_files=True)
            if findings:
                details = "\n".join(f"  {f.rule} @ {f.path}:{f.line}" for f in findings)
                raise AssertionError(f"Secret scan failed on extracted archive:\n{details}")

    sha256 = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    return len(names), sha256


def build_handoff_zip(
    repo_root: Path,
    output_path: Path,
    *,
    require_handoff: bool = True,
) -> tuple[int, int, str]:
    """Create and verify a clean handoff zip archive."""
    repo_root = repo_root.resolve()
    output_path = output_path.resolve()

    # Pre-package secret scan across clean non-ignored files
    findings, _scanned = scan_paths(repo_root, all_files=False)
    if findings:
        details = "\n".join(f"  {f.rule} @ {f.path}:{f.line}" for f in findings)
        raise RuntimeError(f"Pre-package secret scan failed:\n{details}")

    files = collect_package_files(repo_root, require_handoff=require_handoff)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in files:
            rel = path.relative_to(repo_root)
            zf.write(path, arcname=str(rel))

    count, sha256 = verify_zip_archive(output_path)
    return count, output_path.stat().st_size, sha256


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Package clean repository + HANDOFF_REPORT.md into a verified zip.")
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "ipynb-hosting-server-handoff.zip",
        help="Output zip path (default: ./ipynb-hosting-server-handoff.zip).",
    )
    parser.add_argument(
        "--skip-handoff-check",
        action="store_true",
        help="Allow packaging even if HANDOFF_REPORT.md does not exist yet.",
    )
    args = parser.parse_args(argv)

    count, size_bytes, sha256 = build_handoff_zip(
        REPO_ROOT,
        args.output,
        require_handoff=not args.skip_handoff_check,
    )
    size_kb = size_bytes / 1024.0
    print(f"PACKAGED_OK: {args.output.name} ({count} files, {size_kb:.1f} KiB, sha256={sha256})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
