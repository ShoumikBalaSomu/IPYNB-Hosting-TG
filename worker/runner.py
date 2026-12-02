#!/usr/bin/env python3
"""
Standalone sandboxed notebook cell runner executed inside the bot's isolated virtualenv.

Uses only Python standard library modules so bots with `--without-pip` virtualenvs
execute cleanly with zero dependency coupling, main-thread signal delivery (SIGTERM/SIGINT),
and child-side POSIX resource limits.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
from pathlib import Path
from typing import Any


def _set_bounded_rlimit(res_id: int, target: int) -> None:
    if target <= 0:
        return
    try:
        _soft, hard = resource.getrlimit(res_id)
        bounded = target if hard == resource.RLIM_INFINITY else min(target, hard)
        resource.setrlimit(res_id, (bounded, bounded))
    except (OSError, ValueError):
        pass


def apply_child_limits(limits: dict[str, Any]) -> None:
    """Apply POSIX rlimits inside the child interpreter before executing notebook code."""
    if limits.get("disable_core_dumps", True) and hasattr(resource, "RLIMIT_CORE"):
        try:
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except (OSError, ValueError):
            pass

    cpu_seconds = limits.get("cpu_seconds")
    if isinstance(cpu_seconds, int) and cpu_seconds > 0:
        _set_bounded_rlimit(resource.RLIMIT_CPU, cpu_seconds)

    # Virtual address space includes shared libraries; keep a safe floor of 512 MiB
    # while allowing higher configured limits so C-extensions/dlopen never falsely fail.
    mem_bytes = limits.get("memory_bytes")
    if isinstance(mem_bytes, int) and mem_bytes > 0:
        safe_as_bytes = max(mem_bytes * 2, 512 * 1024 * 1024)
        _set_bounded_rlimit(resource.RLIMIT_AS, safe_as_bytes)

    fsize_bytes = limits.get("file_size_bytes")
    if isinstance(fsize_bytes, int) and fsize_bytes > 0:
        _set_bounded_rlimit(resource.RLIMIT_FSIZE, fsize_bytes)

    nofile = limits.get("max_open_files")
    if isinstance(nofile, int) and nofile > 0:
        _set_bounded_rlimit(resource.RLIMIT_NOFILE, nofile)

    nproc = limits.get("max_processes")
    if isinstance(nproc, int) and nproc > 0 and hasattr(resource, "RLIMIT_NPROC"):
        _set_bounded_rlimit(resource.RLIMIT_NPROC, nproc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Execute IPYNB cell plan in isolated process")
    parser.add_argument("--plan", required=True, help="Path to JSON execution plan")
    args = parser.parse_args()

    plan_path = Path(args.plan)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    apply_child_limits(plan.get("limits", {}))

    repo_root = str(Path(__file__).resolve().parents[1])
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    cells = plan.get("cells", [])
    namespace: dict[str, Any] = {
        "__name__": "__main__",
        "__file__": "<ipynb_bot>",
    }

    # Execute in the main thread so SIGTERM/SIGINT signal handlers inside notebooks fire natively.
    for cell in cells:
        idx = cell["cell_index"]
        source = cell["source"]
        code_obj = compile(source, f"cell_{idx}.py", "exec")
        exec(code_obj, namespace, namespace)  # nosec B102 - intentional user bot execution inside isolated sandbox

    return 0


if __name__ == "__main__":
    sys.exit(main())
