"""Sandboxed AST-extracted notebook execution engine with safe %pip/!pip and cell slicing."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import venv
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nbformat

SAFE_PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\]=<>!~,@:+]*$")
SHELL_META_RE = re.compile(r"(?:[;&|`$()\n\r\\]|>>|<<|(?:^|\s)[><])")
ALLOWED_PIP_FLAGS = frozenset({"-q", "--quiet", "--no-deps", "--upgrade", "-U", "--no-cache-dir"})
DISALLOWED_PIP_FLAGS = (
    "--index-url",
    "-i",
    "--extra-index-url",
    "--find-links",
    "-f",
    "--trusted-host",
    "--target",
    "-t",
)


@dataclass
class ExtractedNotebook:
    """Validated, AST-parsed code cells and safe pip package requests."""

    cells: list[dict[str, Any]]
    pip_packages: list[str]
    rejected_magics: list[str]
    total_cells: int


def _cell_source_text(source: Any) -> str:
    if isinstance(source, str):
        return source
    if isinstance(source, list):
        return "".join(str(line) for line in source)
    return ""


def parse_notebook_cells_for_view(nb_dict: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert raw nbformat v4/v5 dict into clean viewer cells."""
    cells_out: list[dict[str, Any]] = []
    for idx, cell in enumerate(nb_dict.get("cells", [])):
        if not isinstance(cell, dict):
            continue
        outputs_summary: list[str] = []
        for out in cell.get("outputs", []) or []:
            if not isinstance(out, dict):
                continue
            otype = out.get("output_type", "")
            if otype == "stream":
                txt = _cell_source_text(out.get("text", ""))
                if txt:
                    outputs_summary.append(txt[:500])
            elif otype in {"execute_result", "display_data"}:
                data = out.get("data", {}) or {}
                if "text/plain" in data:
                    outputs_summary.append(_cell_source_text(data["text/plain"])[:500])
            elif otype == "error":
                ename = out.get("ename", "Error")
                evalue = out.get("evalue", "")
                outputs_summary.append(f"{ename}: {evalue}"[:500])

        cells_out.append(
            {
                "index": idx,
                "cell_type": str(cell.get("cell_type", "code")),
                "source": _cell_source_text(cell.get("source", "")),
                "outputs_summary": outputs_summary,
                "execution_count": cell.get("execution_count"),
            }
        )
    return cells_out


def extract_notebook_cells(
    nb_source: dict[str, Any] | str | Path,
    *,
    start_cell: int | None = None,
    end_cell: int | None = None,
) -> ExtractedNotebook:
    """
    Extract executable Python cells from a notebook (full or [start_cell..end_cell]),
    convert safe `%pip`/`!pip install` magics without shell invocation, block other
    shell magics, and verify Python syntax via `ast.parse`.
    """
    if isinstance(nb_source, (str, Path)):
        nb_path = Path(nb_source)
        raw_dict = json.loads(nb_path.read_text(encoding="utf-8"))
    else:
        raw_dict = nb_source

    if int(raw_dict.get("nbformat", 4)) == 4:
        nb = nbformat.from_dict(raw_dict)
        raw_cells = nb.cells
    else:
        raw_cells = raw_dict.get("cells", [])

    total = len(raw_cells)
    if total == 0:
        raise ValueError("Notebook contains zero cells.")

    s_idx = 0 if start_cell is None else int(start_cell)
    e_idx = (total - 1) if end_cell is None else int(end_cell)
    if s_idx < 0 or e_idx >= total or s_idx > e_idx:
        raise ValueError(
            f"Invalid cell range [{s_idx}..{e_idx}] for notebook with {total} cells (0..{total - 1})."
        )

    extracted: list[dict[str, Any]] = []
    pip_packages: list[str] = []
    rejected_magics: list[str] = []

    for idx in range(s_idx, e_idx + 1):
        cell = raw_cells[idx]
        ctype = cell.get("cell_type") if isinstance(cell, dict) else getattr(cell, "cell_type", "")
        if ctype != "code":
            continue
        raw_src = cell.get("source", "") if isinstance(cell, dict) else getattr(cell, "source", "")
        src_text = _cell_source_text(raw_src)

        cleaned_lines: list[str] = []
        for raw_line in src_text.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("%pip ") or stripped.startswith("!pip ") or stripped.startswith("!pip3 "):
                cmd_part = stripped[1:].strip()
                if SHELL_META_RE.search(cmd_part):
                    rejected_magics.append(
                        f"cell {idx}: blocked shell metacharacters in '{stripped}'"
                    )
                    cleaned_lines.append(f"# [blocked-pip-magic] {stripped}")
                    continue
                try:
                    tokens = shlex.split(cmd_part)
                except ValueError:
                    rejected_magics.append(f"cell {idx}: malformed pip magic '{stripped}'")
                    cleaned_lines.append(f"# [blocked-pip-magic] {stripped}")
                    continue

                if len(tokens) < 3 or tokens[0] not in {"pip", "pip3"} or tokens[1] != "install":
                    rejected_magics.append(f"cell {idx}: unsupported pip subcommand '{stripped}'")
                    cleaned_lines.append(f"# [blocked-pip-magic] {stripped}")
                    continue

                bad_token = False
                cell_pkgs: list[str] = []
                for tok in tokens[2:]:
                    if any(tok == bad or tok.startswith(f"{bad}=") for bad in DISALLOWED_PIP_FLAGS):
                        bad_token = True
                        break
                    if tok.startswith("-") and tok not in ALLOWED_PIP_FLAGS:
                        bad_token = True
                        break
                    if not tok.startswith("-") and not SAFE_PKG_RE.match(tok):
                        bad_token = True
                        break
                    cell_pkgs.append(tok)

                if bad_token or not any(not t.startswith("-") for t in cell_pkgs):
                    rejected_magics.append(f"cell {idx}: unsafe package token in '{stripped}'")
                    cleaned_lines.append(f"# [blocked-pip-magic] {stripped}")
                    continue

                pip_packages.extend(cell_pkgs)
                cleaned_lines.append(f"# [safe-pip-extracted] {' '.join(cell_pkgs)}")
            elif stripped.startswith("!") or stripped.startswith("%"):
                rejected_magics.append(f"cell {idx}: blocked shell/line magic '{stripped}'")
                cleaned_lines.append(f"# [blocked-magic] {stripped}")
            else:
                cleaned_lines.append(raw_line)

        code_src = "\n".join(cleaned_lines)
        ast.parse(code_src, filename=f"cell_{idx}.py", mode="exec")
        extracted.append({"cell_index": idx, "source": code_src})

    return ExtractedNotebook(
        cells=extracted,
        pip_packages=pip_packages,
        rejected_magics=rejected_magics,
        total_cells=total,
    )


def parse_requirements_packages(requirements_text: str) -> list[str]:
    """Safely parse `requirements.txt` lines without shell/index injection."""
    packages: list[str] = []
    for raw_line in requirements_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if SHELL_META_RE.search(line) or line.startswith("-"):
            continue
        if SAFE_PKG_RE.match(line):
            packages.append(line)
    return packages


def ensure_bot_venv(
    workspace_dir: Path,
    *,
    packages: list[str] | None = None,
    requirements_text: str | None = None,
    pip_cache_dir: Path | None = None,
    on_log: Callable[[str], None] | None = None,
) -> Path:
    """
    Create or reuse an isolated per-bot virtualenv at `<workspace_dir>/venv` and perform
    cached `pip install` (`shell=False`) only when dependency specs change.
    """
    workspace_dir.mkdir(parents=True, exist_ok=True)
    venv_dir = workspace_dir / "venv"
    venv_python = venv_dir / "bin" / "python"

    all_pkgs = list(packages or [])
    if requirements_text:
        all_pkgs.extend(parse_requirements_packages(requirements_text))

    # Deduplicate preserving order
    deduped_pkgs = list(dict.fromkeys(p for p in all_pkgs if p and not p.startswith("-")))
    dep_hash = hashlib.sha256("\n".join(sorted(deduped_pkgs)).encode("utf-8")).hexdigest()
    marker_path = venv_dir / ".deps.sha256"

    if venv_python.exists() and marker_path.exists():
        if marker_path.read_text(encoding="utf-8").strip() == dep_hash:
            return venv_python

    need_pip = bool(deduped_pkgs)
    if not venv_python.exists():
        if on_log:
            on_log(f"Creating isolated virtualenv at {venv_dir}")
        venv.create(str(venv_dir), with_pip=need_pip, symlinks=True)

    if need_pip:
        # Ensure pip is available if venv was initially created --without-pip
        pip_check = subprocess.run(
            [str(venv_python), "-m", "pip", "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        if pip_check.returncode != 0:
            subprocess.run(
                [str(venv_python), "-m", "ensurepip", "--upgrade"],
                capture_output=True,
                text=True,
                check=True,
            )

        cache_dir = pip_cache_dir or (workspace_dir.parent / ".pip-cache")
        cache_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(venv_python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--cache-dir",
            str(cache_dir),
            *deduped_pkgs,
        ]
        if on_log:
            on_log(f"Installing packages into bot venv: {' '.join(deduped_pkgs)}")
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
        if proc.stdout and on_log:
            for line in proc.stdout.splitlines():
                on_log(line)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "pip install failed").strip()
            raise RuntimeError(f"pip install failed (exit {proc.returncode}): {err}")

    marker_path.write_text(dep_hash, encoding="utf-8")
    return venv_python


def build_execution_plan(
    *,
    bot_id: str,
    cells: list[dict[str, Any]],
    limits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create the JSON execution plan consumed by `worker/runner.py`."""
    return {
        "bot_id": bot_id,
        "cells": cells,
        "limits": limits or {},
    }
