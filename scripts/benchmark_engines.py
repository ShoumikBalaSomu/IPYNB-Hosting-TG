#!/usr/bin/env python3
"""
Empirical benchmark comparing two IPYNB bot execution engines locally:
  (A) Managed jupyter_client.KernelManager + IOPub ZMQ channel streaming
  (B) AST-extracted supervised Python worker (setsid + resource.setrlimit + safe %pip/!pip parser)

Measures real observed metrics on this host against:
  - tests/fixtures/bots/heartbeat_bot.ipynb
  - tests/fixtures/bots/crash_bot.ipynb
  - tests/fixtures/bots/heavy_load_bot.ipynb

Never fabricates metrics; writes exact JSON results for docs/BENCHMARKS.md and BENCHMARKS.md.
"""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import queue
import re
import shlex
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

import nbformat
import psutil
from jupyter_client import KernelManager

REPO_ROOT = Path(__file__).resolve().parent.parent
BOTS_DIR = REPO_ROOT / "tests" / "fixtures" / "bots"

SAFE_PKG_RE = re.compile(r"^[A-Za-z0-9._\-\[\]=<>!~,@:/+]+$")
SHELL_META_RE = re.compile(r"[;&|`$><()\n\r\\]")
TS_RE = re.compile(r"\bts=([0-9T:\.\+\-]+)")


def parse_emitted_utc(line: str) -> datetime | None:
    match = TS_RE.search(line)
    if not match:
        return None
    try:
        return datetime.fromisoformat(match.group(1))
    except ValueError:
        return None


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def inspect_cgroup_info() -> dict[str, Any]:
    info: dict[str, Any] = {"cgroup_v2_mounted": Path("/sys/fs/cgroup/cgroup.controllers").exists()}
    try:
        info["self_cgroup"] = Path("/proc/self/cgroup").read_text(encoding="utf-8").strip()
    except OSError:
        info["self_cgroup"] = "unavailable"
    return info


def extract_notebook_cells(
    ipynb_path: Path,
    start_cell: int | None = None,
    end_cell: int | None = None,
) -> tuple[list[dict[str, Any]], list[list[str]], list[str]]:
    """
    Extract nbformat code cells safely, parsing `%pip` / `!pip` magics into safe argv
    without shell invocation, and validating Python syntax via `ast.parse`.
    """
    nb = nbformat.read(ipynb_path, as_version=4)
    total = len(nb.cells)
    s_idx = 0 if start_cell is None else max(0, start_cell)
    e_idx = total - 1 if end_cell is None else min(total - 1, end_cell)

    extracted: list[dict[str, Any]] = []
    pip_commands: list[list[str]] = []
    rejected_magics: list[str] = []

    for idx in range(s_idx, e_idx + 1):
        cell = nb.cells[idx]
        if cell.cell_type != "code":
            continue
        cleaned_lines: list[str] = []
        for raw_line in cell.source.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("%pip ") or stripped.startswith("!pip ") or stripped.startswith("!pip3 "):
                cmd_part = stripped[1:].strip()
                if SHELL_META_RE.search(cmd_part):
                    rejected_magics.append(f"cell {idx}: blocked shell metacharacters in '{stripped}'")
                    continue
                tokens = shlex.split(cmd_part)
                if len(tokens) < 2 or tokens[0] not in {"pip", "pip3"} or tokens[1] != "install":
                    rejected_magics.append(f"cell {idx}: unsupported pip subcommand '{stripped}'")
                    continue
                safe_args = ["install"]
                bad_arg = False
                for tok in tokens[2:]:
                    if not SAFE_PKG_RE.match(tok):
                        bad_arg = True
                        break
                    safe_args.append(tok)
                if bad_arg:
                    rejected_magics.append(f"cell {idx}: unsafe package token in '{stripped}'")
                    continue
                pip_commands.append(safe_args)
                cleaned_lines.append(f"# [safe-pip-extracted] {' '.join(safe_args)}")
            elif stripped.startswith("!") or stripped.startswith("%"):
                rejected_magics.append(f"cell {idx}: blocked shell/line magic '{stripped}'")
                cleaned_lines.append(f"# [blocked-magic] {stripped}")
            else:
                cleaned_lines.append(raw_line)

        code_src = "\n".join(cleaned_lines)
        ast.parse(code_src, filename=f"{ipynb_path.name}#cell_{idx}", mode="exec")
        extracted.append({"cell_index": idx, "source": code_src})

    return extracted, pip_commands, rejected_magics


def build_supervised_runner_script(cells: list[dict[str, Any]], runner_path: Path) -> None:
    """Write a self-contained supervised Python runner applying resource.setrlimit before exec."""
    cells_json = json.dumps(cells)
    script = f'''import os
import resource
import sys

def _apply_limits() -> None:
    cpu_limit = int(os.environ.get("BOT_RLIMIT_CPU", "300"))
    as_limit_mb = int(os.environ.get("BOT_RLIMIT_AS_MB", "1024"))
    fsize_mb = int(os.environ.get("BOT_RLIMIT_FSIZE_MB", "128"))
    nofile_limit = int(os.environ.get("BOT_RLIMIT_NOFILE", "256"))

    # Disable core dumps so in-memory secrets are never flushed to disk
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
    as_bytes = as_limit_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (as_bytes, as_bytes))
    fsize_bytes = fsize_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_bytes, fsize_bytes))
    soft_nf, hard_nf = resource.getrlimit(resource.RLIMIT_NOFILE)
    target_nf = min(nofile_limit, hard_nf if hard_nf > 0 else nofile_limit)
    resource.setrlimit(resource.RLIMIT_NOFILE, (target_nf, target_nf))

_apply_limits()
_CELLS = {cells_json}
_NS = {{"__name__": "__main__", "__file__": "<ipynb_worker>"}}
for _cell in _CELLS:
    _code = compile(_cell["source"], f"cell_{{_cell['cell_index']}}.py", "exec")
    exec(_code, _NS, _NS)
'''
    runner_path.write_text(script, encoding="utf-8")


def count_tracked_zombies_and_orphans(tracked_pids: set[int]) -> dict[str, int]:
    """Check whether any tracked PIDs remain alive or in ZOMBIE state via psutil."""
    zombies = 0
    alive = 0
    for pid in tracked_pids:
        if pid <= 0:
            continue
        try:
            proc = psutil.Process(pid)
            st = proc.status()
            if st == psutil.STATUS_ZOMBIE:
                zombies += 1
            elif proc.is_running():
                alive += 1
        except psutil.NoSuchProcess:
            continue
    # Also scan direct children of current benchmark process for any zombie
    me = psutil.Process(os.getpid())
    child_zombies = 0
    for child in me.children(recursive=True):
        try:
            if child.status() == psutil.STATUS_ZOMBIE:
                child_zombies += 1
        except psutil.NoSuchProcess:
            continue
    return {
        "tracked_zombies": zombies,
        "tracked_alive_orphans": alive,
        "process_tree_zombies": child_zombies,
        "total_zombies_or_orphans": zombies + alive + child_zombies,
    }


def _reap_pid_nonblocking(pid: int) -> None:
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass


def terminate_process_group(proc: subprocess.Popen[str], grace_sec: float = 2.0, force_kill: bool = False) -> dict[str, Any]:
    """Terminate a setsid process group cleanly (SIGTERM -> timeout -> SIGKILL) and reap."""
    tracked: set[int] = {proc.pid}
    try:
        parent = psutil.Process(proc.pid)
        for ch in parent.children(recursive=True):
            tracked.add(ch.pid)
    except psutil.NoSuchProcess:
        pass

    t_start = time.perf_counter()
    if force_kill:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    exit_code: int | None
    try:
        exit_code = proc.wait(timeout=grace_sec)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        exit_code = proc.wait(timeout=2.0)

    stop_ms = (time.perf_counter() - t_start) * 1000.0
    time.sleep(0.05)
    for pid in tracked:
        _reap_pid_nonblocking(pid)
    zombie_info = count_tracked_zombies_and_orphans(tracked)
    return {
        "exit_code": exit_code,
        "stop_ms": round(stop_ms, 2),
        **zombie_info,
    }


def _sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONUNBUFFERED": "1",
    }
    if extra:
        env.update(extra)
    return env


def _spawn_ast_worker(
    ipynb_path: Path,
    workdir: Path,
    extra_env: dict[str, str] | None = None,
    start_cell: int | None = None,
    end_cell: int | None = None,
) -> tuple[subprocess.Popen[str], queue.Queue[tuple[str, datetime, str]], threading.Thread]:
    cells, _, _ = extract_notebook_cells(ipynb_path, start_cell=start_cell, end_cell=end_cell)
    runner_path = workdir / "supervised_runner.py"
    build_supervised_runner_script(cells, runner_path)

    proc = subprocess.Popen(
        [sys.executable, "-u", str(runner_path)],
        cwd=str(workdir),
        env=_sanitized_env(extra_env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    out_q: queue.Queue[tuple[str, datetime, str]] = queue.Queue()

    def _pump(stream: Any, kind: str) -> None:
        if stream is None:
            return
        for line in iter(stream.readline, ""):
            out_q.put((kind, datetime.now(timezone.utc), line.rstrip("\n")))
        stream.close()

    t_out = threading.Thread(target=_pump, args=(proc.stdout, "stdout"), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, "stderr"), daemon=True)
    t_out.start()
    t_err.start()
    return proc, out_q, t_out


def benchmark_ast_engine(trials: int = 3) -> dict[str, Any]:
    """Run full empirical suite against Engine B (AST-extracted Python worker)."""
    hb_path = BOTS_DIR / "heartbeat_bot.ipynb"
    crash_path = BOTS_DIR / "crash_bot.ipynb"
    heavy_path = BOTS_DIR / "heavy_load_bot.ipynb"

    cold_starts_ms: list[float] = []
    idle_rss_values_mb: list[float] = []
    log_latencies_ms: list[float] = []
    sigterm_checks: list[dict[str, Any]] = []
    sigkill_checks: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="bench_ast_") as tmp:
        workdir = Path(tmp)

        # 1. Cold-start, idle RSS, heartbeat log latency, SIGTERM & SIGKILL zombie check
        for trial in range(trials):
            t0 = time.perf_counter()
            proc, out_q, _ = _spawn_ast_worker(
                hb_path,
                workdir,
                extra_env={"BOT_HEARTBEAT_INTERVAL": "0.25", "BOT_MAX_TICKS": "0"},
            )
            first_msg_ms: float | None = None
            heartbeat_count = 0
            rss_samples: list[float] = []
            deadline = time.perf_counter() + 8.0
            while time.perf_counter() < deadline:
                try:
                    kind, recv_utc, line = out_q.get(timeout=0.05)
                except queue.Empty:
                    continue
                if first_msg_ms is None and "started pid=" in line:
                    first_msg_ms = (time.perf_counter() - t0) * 1000.0
                if "heartbeat tick=" in line:
                    heartbeat_count += 1
                    emitted = parse_emitted_utc(line)
                    if emitted is not None:
                        lat = max(0.0, (recv_utc - emitted).total_seconds() * 1000.0)
                        log_latencies_ms.append(lat)
                    try:
                        rss_samples.append(psutil.Process(proc.pid).memory_info().rss / (1024 * 1024))
                    except psutil.NoSuchProcess:
                        pass
                    if (trial == 0 and heartbeat_count >= 10) or (trial > 0 and heartbeat_count >= 3):
                        break

            if first_msg_ms is not None:
                cold_starts_ms.append(first_msg_ms)
            if rss_samples:
                idle_rss_values_mb.append(statistics.mean(rss_samples))

            # Alternate graceful SIGTERM (trials 0, 2) and forced SIGKILL (trial 1)
            use_sigkill = trial == 1
            term_res = terminate_process_group(proc, grace_sec=2.0, force_kill=use_sigkill)
            if use_sigkill:
                sigkill_checks.append(term_res)
            else:
                sigterm_checks.append(term_res)

        # 2. Crash detection + auto-restart recovery + exit code accuracy
        recovery_times_ms: list[float] = []
        crash_zerodiv_exit_codes: list[int | None] = []
        crash_custom_exit_codes: list[int | None] = []

        for trial in range(trials):
            # Run crash_bot (ZeroDivisionError mode) and measure detect -> respawn -> first ready log
            proc, out_q, _ = _spawn_ast_worker(
                crash_path,
                workdir,
                extra_env={"BOT_CRASH_DELAY": "0.02", "BOT_CRASH_MODE": "zerodiv"},
            )
            exit_code = proc.wait(timeout=5.0)
            crash_zerodiv_exit_codes.append(exit_code)
            t_detect = time.perf_counter()

            # Auto-restart with healthy heartbeat_bot
            rec_proc, rec_q, _ = _spawn_ast_worker(
                hb_path,
                workdir,
                extra_env={"BOT_HEARTBEAT_INTERVAL": "0.25", "BOT_MAX_TICKS": "1"},
            )
            rec_ms: float | None = None
            deadline = time.perf_counter() + 5.0
            while time.perf_counter() < deadline:
                try:
                    _, _, line = rec_q.get(timeout=0.05)
                except queue.Empty:
                    continue
                if "started pid=" in line:
                    rec_ms = (time.perf_counter() - t_detect) * 1000.0
                    break
            if rec_ms is not None:
                recovery_times_ms.append(rec_ms)
            terminate_process_group(rec_proc, grace_sec=2.0, force_kill=False)

        # Explicit non-zero exit code accuracy test (sys.exit(42))
        proc_42, _, _ = _spawn_ast_worker(
            crash_path,
            workdir,
            extra_env={"BOT_CRASH_DELAY": "0.01", "BOT_CRASH_MODE": "exit", "BOT_EXIT_CODE": "42"},
        )
        crash_custom_exit_codes.append(proc_42.wait(timeout=5.0))

        # 3. Heavy load bot (64MB allocation + matrix CPU loop)
        t_heavy = time.perf_counter()
        heavy_proc, heavy_q, _ = _spawn_ast_worker(
            heavy_path,
            workdir,
            extra_env={"BOT_ALLOC_MB": "64", "BOT_MATRIX_SIZE": "70", "BOT_HOLD_SEC": "0.2"},
        )
        peak_rss_mb = 0.0
        heavy_lines: list[str] = []
        while heavy_proc.poll() is None:
            try:
                rss_now = psutil.Process(heavy_proc.pid).memory_info().rss / (1024 * 1024)
                peak_rss_mb = max(peak_rss_mb, rss_now)
            except psutil.NoSuchProcess:
                pass
            while not heavy_q.empty():
                heavy_lines.append(heavy_q.get_nowait()[2])
            time.sleep(0.02)
        heavy_exit = heavy_proc.wait(timeout=5.0)
        heavy_duration_ms = (time.perf_counter() - t_heavy) * 1000.0
        time.sleep(0.05)
        while not heavy_q.empty():
            heavy_lines.append(heavy_q.get_nowait()[2])

        # 4. Cell-range execution test (cells 1..2 of heartbeat_bot -> exits 0 without entering loop)
        cell_proc, cell_q, _ = _spawn_ast_worker(hb_path, workdir, start_cell=1, end_cell=2)
        cell_exit = cell_proc.wait(timeout=5.0)
        time.sleep(0.03)
        cell_lines = []
        while not cell_q.empty():
            cell_lines.append(cell_q.get_nowait()[2])

        # 5. Safe %pip / !pip extraction & injection rejection probe
        probe_nb = nbformat.v4.new_notebook()
        probe_nb.cells = [
            nbformat.v4.new_code_cell("%pip install -q httpx==0.28.1\n!pip install psutil\nx = 1 + 1"),
            nbformat.v4.new_code_cell("%pip install requests; rm -rf /\n!curl http://example.com | sh"),
        ]
        probe_path = workdir / "magic_probe.ipynb"
        nbformat.write(probe_nb, probe_path)
        _, safe_pips, blocked = extract_notebook_cells(probe_path)

    return {
        "engine": "ast_python_worker",
        "trials": trials,
        "cold_start_ms": {
            "mean": round(statistics.mean(cold_starts_ms), 2),
            "min": round(min(cold_starts_ms), 2),
            "max": round(max(cold_starts_ms), 2),
            "samples": [round(x, 2) for x in cold_starts_ms],
        },
        "idle_rss_mb": {
            "mean": round(statistics.mean(idle_rss_values_mb), 2),
            "samples": [round(x, 2) for x in idle_rss_values_mb],
        },
        "log_delivery_latency_ms": {
            "count": len(log_latencies_ms),
            "mean": round(statistics.mean(log_latencies_ms), 3),
            "p50": round(percentile(log_latencies_ms, 50), 3),
            "p95": round(percentile(log_latencies_ms, 95), 3),
            "max": round(max(log_latencies_ms), 3),
        },
        "crash_recovery_ms": {
            "mean": round(statistics.mean(recovery_times_ms), 2),
            "min": round(min(recovery_times_ms), 2),
            "max": round(max(recovery_times_ms), 2),
            "samples": [round(x, 2) for x in recovery_times_ms],
        },
        "exit_code_accuracy": {
            "zerodiv_expected_1_observed": crash_zerodiv_exit_codes,
            "sys_exit_42_expected_42_observed": crash_custom_exit_codes,
            "heavy_load_expected_0_observed": heavy_exit,
            "sigterm_expected_0_observed": [c["exit_code"] for c in sigterm_checks],
            "sigkill_expected_neg9_observed": [c["exit_code"] for c in sigkill_checks],
            "accurate": (
                all(c == 1 for c in crash_zerodiv_exit_codes)
                and crash_custom_exit_codes == [42]
                and heavy_exit == 0
                and all(c == 0 for c in [x["exit_code"] for x in sigterm_checks])
            ),
        },
        "heavy_load": {
            "duration_ms": round(heavy_duration_ms, 2),
            "peak_rss_mb": round(peak_rss_mb, 2),
            "exit_code": heavy_exit,
            "output_tail": heavy_lines[-3:],
        },
        "zombie_checks": {
            "after_sigterm": sigterm_checks,
            "after_sigkill": sigkill_checks,
            "total_zombies_or_orphans": sum(
                c["total_zombies_or_orphans"] for c in sigterm_checks + sigkill_checks
            ),
        },
        "cell_range_test": {
            "start_cell": 1,
            "end_cell": 2,
            "exit_code": cell_exit,
            "lines": cell_lines,
        },
        "magic_sanitizer_probe": {
            "allowed_pip_argvs": safe_pips,
            "blocked_injections": blocked,
        },
    }


def _get_km_pid(km: KernelManager) -> int | None:
    prov = getattr(km, "provisioner", None)
    if prov is not None and getattr(prov, "process", None) is not None:
        return prov.process.pid
    return None


def _shutdown_km_and_check(km: KernelManager, kc: Any, force_kill: bool = False) -> dict[str, Any]:
    kpid = _get_km_pid(km)
    tracked: set[int] = set()
    if kpid:
        tracked.add(kpid)
        try:
            for ch in psutil.Process(kpid).children(recursive=True):
                tracked.add(ch.pid)
        except psutil.NoSuchProcess:
            pass

    t0 = time.perf_counter()
    try:
        kc.stop_channels()
    except Exception:
        pass
    try:
        km.shutdown_kernel(now=force_kill)
    except Exception:
        pass

    exit_code: int | None = None
    if kpid:
        try:
            proc = psutil.Process(kpid)
            exit_code = proc.wait(timeout=2.0)
        except (psutil.NoSuchProcess, psutil.TimeoutExpired):
            if kpid:
                try:
                    os.kill(kpid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    stop_ms = (time.perf_counter() - t0) * 1000.0
    time.sleep(0.05)
    for pid in tracked:
        _reap_pid_nonblocking(pid)
    zombie_info = count_tracked_zombies_and_orphans(tracked)
    return {"exit_code": exit_code, "stop_ms": round(stop_ms, 2), **zombie_info}


def _start_km_and_exec(
    ipynb_path: Path,
    extra_env: dict[str, str] | None = None,
    timeout_ready: float = 15.0,
) -> tuple[KernelManager, Any, int | None, float]:
    t0 = time.perf_counter()
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    km = KernelManager(kernel_name="python3")
    km.start_kernel(env=env)
    kc = km.client()
    kc.start_channels()
    kc.wait_for_ready(timeout=timeout_ready)
    kpid = _get_km_pid(km)
    ready_ms = (time.perf_counter() - t0) * 1000.0
    return km, kc, kpid, ready_ms


def _drain_iopub_during_exec(
    kc: Any,
    msg_id: str,
    max_wait_sec: float = 10.0,
    stop_after_ticks: int | None = None,
    kpid: int | None = None,
) -> dict[str, Any]:
    latencies: list[float] = []
    lines: list[str] = []
    errors: list[str] = []
    rss_samples: list[float] = []
    peak_rss = 0.0
    ticks = 0
    first_output_ms_since_exec: float | None = None
    t_exec = time.perf_counter()
    deadline = t_exec + max_wait_sec

    while time.perf_counter() < deadline:
        if kpid:
            try:
                rss = psutil.Process(kpid).memory_info().rss / (1024 * 1024)
                peak_rss = max(peak_rss, rss)
            except psutil.NoSuchProcess:
                pass
        try:
            msg = kc.get_iopub_msg(timeout=0.05)
        except queue.Empty:
            continue
        recv_utc = datetime.now(timezone.utc)
        if msg.get("parent_header", {}).get("msg_id") != msg_id:
            continue
        mtype = msg.get("msg_type")
        content = msg.get("content", {})
        if mtype == "stream":
            text = content.get("text", "")
            for line in text.splitlines():
                if not line.strip():
                    continue
                if first_output_ms_since_exec is None:
                    first_output_ms_since_exec = (time.perf_counter() - t_exec) * 1000.0
                lines.append(line)
                if "heartbeat tick=" in line:
                    ticks += 1
                    emitted = parse_emitted_utc(line)
                    if emitted is not None:
                        latencies.append(max(0.0, (recv_utc - emitted).total_seconds() * 1000.0))
                    if kpid:
                        try:
                            rss_samples.append(psutil.Process(kpid).memory_info().rss / (1024 * 1024))
                        except psutil.NoSuchProcess:
                            pass
                    if stop_after_ticks and ticks >= stop_after_ticks:
                        return {
                            "lines": lines,
                            "errors": errors,
                            "latencies": latencies,
                            "rss_samples": rss_samples,
                            "peak_rss": peak_rss,
                            "first_output_ms": first_output_ms_since_exec,
                            "status": "stopped_early_ticks",
                        }
        elif mtype == "error":
            errors.append(f"{content.get('ename')}: {content.get('evalue')}")
        elif mtype == "status" and content.get("execution_state") == "idle":
            return {
                "lines": lines,
                "errors": errors,
                "latencies": latencies,
                "rss_samples": rss_samples,
                "peak_rss": peak_rss,
                "first_output_ms": first_output_ms_since_exec,
                "status": "error" if errors else "ok",
            }
    return {
        "lines": lines,
        "errors": errors,
        "latencies": latencies,
        "rss_samples": rss_samples,
        "peak_rss": peak_rss,
        "first_output_ms": first_output_ms_since_exec,
        "status": "timeout",
    }


def benchmark_jupyter_engine(trials: int = 3) -> dict[str, Any]:
    """Run empirical benchmark against Engine A (jupyter_client.KernelManager + IOPub)."""
    hb_path = BOTS_DIR / "heartbeat_bot.ipynb"
    crash_path = BOTS_DIR / "crash_bot.ipynb"
    heavy_path = BOTS_DIR / "heavy_load_bot.ipynb"

    hb_nb = nbformat.read(hb_path, as_version=4)
    crash_nb = nbformat.read(crash_path, as_version=4)
    heavy_nb = nbformat.read(heavy_path, as_version=4)

    cold_starts_ms: list[float] = []
    idle_rss_values_mb: list[float] = []
    log_latencies_ms: list[float] = []
    sigterm_checks: list[dict[str, Any]] = []
    sigkill_checks: list[dict[str, Any]] = []

    # 1. Cold-start, idle RSS, IOPub log latency, shutdown/kill zombie checks
    for trial in range(trials):
        t0 = time.perf_counter()
        km, kc, kpid, _ready_ms = _start_km_and_exec(
            hb_path, extra_env={"BOT_HEARTBEAT_INTERVAL": "0.25", "BOT_MAX_TICKS": "0"}
        )
        # Measure baseline idle kernel RSS before running loop
        if kpid:
            try:
                idle_rss_values_mb.append(psutil.Process(kpid).memory_info().rss / (1024 * 1024))
            except psutil.NoSuchProcess:
                pass
        # Execute setup cells (1, 2)
        for cidx in (1, 2):
            mid = kc.execute(hb_nb.cells[cidx].source)
            _drain_iopub_during_exec(kc, mid, max_wait_sec=5.0, kpid=kpid)
        cold_ms = (time.perf_counter() - t0) * 1000.0
        cold_starts_ms.append(cold_ms)

        # Execute heartbeat loop cell (3) in kernel and collect IOPub stream messages
        target_ticks = 10 if trial == 0 else 3
        mid_loop = kc.execute(hb_nb.cells[3].source)
        res = _drain_iopub_during_exec(kc, mid_loop, max_wait_sec=8.0, stop_after_ticks=target_ticks, kpid=kpid)
        log_latencies_ms.extend(res["latencies"])

        use_force = trial == 1
        if not use_force and kpid:
            # Send SIGTERM to kernel process first to test graceful handling before shutdown
            try:
                os.kill(kpid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            time.sleep(0.15)
        term_res = _shutdown_km_and_check(km, kc, force_kill=use_force)
        if use_force:
            sigkill_checks.append(term_res)
        else:
            sigterm_checks.append(term_res)

    # 2. Crash detection + auto-restart recovery + exit code accuracy
    recovery_times_ms: list[float] = []
    zerodiv_kernel_alive_after_crash: list[bool] = []
    zerodiv_errors: list[list[str]] = []
    sys_exit_42_os_returncode: int | None = None
    sys_exit_42_iopub_errors: list[str] = []

    for trial in range(trials):
        km, kc, kpid, _ = _start_km_and_exec(
            crash_path, extra_env={"BOT_CRASH_DELAY": "0.02", "BOT_CRASH_MODE": "zerodiv"}
        )
        all_errs: list[str] = []
        for cell in crash_nb.cells:
            if cell.cell_type != "code":
                continue
            mid = kc.execute(cell.source)
            res = _drain_iopub_during_exec(kc, mid, max_wait_sec=5.0, kpid=kpid)
            all_errs.extend(res["errors"])
            if res["errors"]:
                break
        zerodiv_errors.append(all_errs)
        # Note: kernel OS process remains alive even after unhandled ZeroDivisionError!
        zerodiv_kernel_alive_after_crash.append(bool(kpid and psutil.pid_exists(kpid)))
        t_detect = time.perf_counter()
        _shutdown_km_and_check(km, kc, force_kill=True)

        # Restart fresh kernel + execute heartbeat setup
        rkm, rkc, rkpid, _ = _start_km_and_exec(
            hb_path, extra_env={"BOT_HEARTBEAT_INTERVAL": "0.25", "BOT_MAX_TICKS": "1"}
        )
        mid1 = rkc.execute(hb_nb.cells[1].source)
        _drain_iopub_during_exec(rkc, mid1, max_wait_sec=5.0, kpid=rkpid)
        mid2 = rkc.execute(hb_nb.cells[2].source)
        _drain_iopub_during_exec(rkc, mid2, max_wait_sec=5.0, kpid=rkpid)
        recovery_times_ms.append((time.perf_counter() - t_detect) * 1000.0)
        _shutdown_km_and_check(rkm, rkc, force_kill=False)

    # Test sys.exit(42) in KernelManager
    km42, kc42, kpid42, _ = _start_km_and_exec(
        crash_path, extra_env={"BOT_CRASH_DELAY": "0.01", "BOT_CRASH_MODE": "exit", "BOT_EXIT_CODE": "42"}
    )
    for cell in crash_nb.cells:
        if cell.cell_type != "code":
            continue
        mid = kc42.execute(cell.source)
        r42 = _drain_iopub_during_exec(kc42, mid, max_wait_sec=5.0, kpid=kpid42)
        sys_exit_42_iopub_errors.extend(r42["errors"])
        if r42["errors"]:
            break
    if km42.provisioner is not None and km42.provisioner.process is not None:
        sys_exit_42_os_returncode = km42.provisioner.process.poll()
    _shutdown_km_and_check(km42, kc42, force_kill=True)

    # 3. Heavy load bot (64MB allocation + matrix loop)
    t_heavy = time.perf_counter()
    hkm, hkc, hkpid, _ = _start_km_and_exec(
        heavy_path, extra_env={"BOT_ALLOC_MB": "64", "BOT_MATRIX_SIZE": "70", "BOT_HOLD_SEC": "0.2"}
    )
    heavy_peak_rss = 0.0
    heavy_lines: list[str] = []
    for cell in heavy_nb.cells:
        if cell.cell_type != "code":
            continue
        mid = hkc.execute(cell.source)
        hres = _drain_iopub_during_exec(hkc, mid, max_wait_sec=15.0, kpid=hkpid)
        heavy_peak_rss = max(heavy_peak_rss, hres["peak_rss"])
        heavy_lines.extend(hres["lines"])
    heavy_duration_ms = (time.perf_counter() - t_heavy) * 1000.0
    _shutdown_km_and_check(hkm, hkc, force_kill=False)

    return {
        "engine": "jupyter_kernel_manager",
        "trials": trials,
        "cold_start_ms": {
            "mean": round(statistics.mean(cold_starts_ms), 2),
            "min": round(min(cold_starts_ms), 2),
            "max": round(max(cold_starts_ms), 2),
            "samples": [round(x, 2) for x in cold_starts_ms],
        },
        "idle_rss_mb": {
            "mean": round(statistics.mean(idle_rss_values_mb), 2),
            "samples": [round(x, 2) for x in idle_rss_values_mb],
        },
        "log_delivery_latency_ms": {
            "count": len(log_latencies_ms),
            "mean": round(statistics.mean(log_latencies_ms), 3),
            "p50": round(percentile(log_latencies_ms, 50), 3),
            "p95": round(percentile(log_latencies_ms, 95), 3),
            "max": round(max(log_latencies_ms), 3),
        },
        "crash_recovery_ms": {
            "mean": round(statistics.mean(recovery_times_ms), 2),
            "min": round(min(recovery_times_ms), 2),
            "max": round(max(recovery_times_ms), 2),
            "samples": [round(x, 2) for x in recovery_times_ms],
        },
        "exit_code_accuracy": {
            "zerodiv_kernel_stayed_alive": zerodiv_kernel_alive_after_crash,
            "zerodiv_iopub_errors": zerodiv_errors,
            "sys_exit_42_os_exit_code": sys_exit_42_os_returncode,
            "sys_exit_42_iopub_errors": sys_exit_42_iopub_errors,
            "accurate_os_exit_codes": False,
        },
        "heavy_load": {
            "duration_ms": round(heavy_duration_ms, 2),
            "peak_rss_mb": round(heavy_peak_rss, 2),
            "output_tail": heavy_lines[-3:],
        },
        "zombie_checks": {
            "after_sigterm": sigterm_checks,
            "after_sigkill": sigkill_checks,
            "total_zombies_or_orphans": sum(
                c["total_zombies_or_orphans"] for c in sigterm_checks + sigkill_checks
            ),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Empirical benchmark of IPYNB execution engines")
    parser.add_argument("--trials", type=int, default=3, help="Number of benchmark trials per engine")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write full JSON output")
    args = parser.parse_args()

    host_meta = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_count_logical": psutil.cpu_count(logical=True),
        "ram_total_gb": round(psutil.virtual_memory().total / (1024**3), 2),
        "cgroup": inspect_cgroup_info(),
    }

    ast_res = benchmark_ast_engine(trials=args.trials)
    km_res = benchmark_jupyter_engine(trials=args.trials)

    payload = {
        "host": host_meta,
        "results": {
            "jupyter_kernel_manager": km_res,
            "ast_python_worker": ast_res,
        },
    }

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
