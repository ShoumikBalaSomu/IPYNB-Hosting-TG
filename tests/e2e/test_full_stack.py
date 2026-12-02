"""Full-stack live end-to-end QA suite spinning up real Uvicorn + NodeAgent processes.

Verifies Features 1-4 and all critical security controls over real localhost TCP
HTTP, WebSocket, and Server-Sent Events (SSE) connections without ASGI mocks.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import psutil
import pyotp
import pytest
import websockets

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "bots"
PYTHON_BIN = sys.executable


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until(
    predicate: Any,
    *,
    timeout: float = 15.0,
    interval: float = 0.15,
    desc: str = "condition",
) -> Any:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            val = predicate()
            if val:
                return val
        except Exception as exc:  # noqa: BLE001 - retry while polling live server
            last_err = exc
        time.sleep(interval)
    raise AssertionError(f"Timed out waiting for {desc} after {timeout}s (last_err={last_err})")


def _terminate_proc_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
        proc.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        with contextlib.suppress(Exception):
            proc.wait(timeout=3)


def _count_zombie_children() -> int:
    zombies = 0
    for p in psutil.process_iter(["pid", "ppid", "status"]):
        try:
            if p.info["ppid"] == os.getpid() and p.info["status"] == psutil.STATUS_ZOMBIE:
                zombies += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return zombies


async def _collect_ws_events(
    ws_url: str,
    cookies: dict[str, str],
    *,
    expected_events: set[str],
    timeout: float = 8.0,
) -> list[dict[str, Any]]:
    cookie_hdr = "; ".join(f"{k}={v}" for k, v in cookies.items())
    collected: list[dict[str, Any]] = []
    async with websockets.connect(
        ws_url,
        additional_headers={"Cookie": cookie_hdr},
        open_timeout=5.0,
    ) as ws:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            msg = json.loads(raw)
            collected.append(msg)
            if msg.get("event") in expected_events and msg.get("event") != "ping":
                # Keep grabbing buffered lines briefly, then return
                if len(collected) >= 2:
                    break
    return collected


async def _collect_sse_log_event(
    sse_url: str,
    cookies: dict[str, str],
    *,
    timeout: float = 8.0,
) -> list[str]:
    events: list[str] = []
    async with httpx.AsyncClient(cookies=cookies, timeout=timeout) as aclient:
        async with aclient.stream("GET", sse_url) as resp:
            assert resp.status_code == 200
            async for line in resp.aiter_lines():
                if line.startswith("event:") or line.startswith("data:"):
                    events.append(line)
                if sum(1 for item in events if item.startswith("event: log.line")) >= 1 and any(
                    item.startswith("data:") for item in events
                ):
                    break
    return events


def _build_risky_notebook_bytes() -> bytes:
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}
        },
        "cells": [
            {
                "cell_type": "code",
                "execution_count": None,
                "id": "cell0",
                "metadata": {},
                "outputs": [],
                "source": [
                    "import os\n",
                    "import subprocess\n",
                    "if False:\n",
                    "    subprocess.run(['echo', 'probe'])\n",
                    "    eval('1 + 1')\n",
                    "print('safe startup', flush=True)\n",
                ],
            }
        ],
    }
    return json.dumps(nb).encode("utf-8")


def test_full_stack_live_uvicorn_worker_and_all_features(tmp_path: Path) -> None:
    """Exercise Features 1-4 + security controls against real Uvicorn & NodeAgent processes."""
    api_port = _free_port()
    worker_health_port = _free_port()
    base_url = f"http://127.0.0.1:{api_port}"
    ws_base = f"ws://127.0.0.1:{api_port}"

    data_dir = tmp_path / "data"
    workspaces_dir = tmp_path / "workspaces"
    worker_ws_dir = tmp_path / "worker_workspaces"
    db_path = tmp_path / "e2e_host.db"

    jwt_secret = secrets.token_urlsafe(40)
    master_key = secrets.token_urlsafe(40)
    fed_token = secrets.token_urlsafe(32)

    backend_env = os.environ.copy()
    backend_env.update(
        {
            "APP_ENV": "test",
            "HOST": "127.0.0.1",
            "PORT": str(api_port),
            "DATABASE_URL": f"sqlite+aiosqlite:///{db_path}",
            "REDIS_URL": "",
            "JWT_SECRET": jwt_secret,
            "MASTER_KEY": master_key,
            "FEDERATION_TOKEN": fed_token,
            "CORS_ORIGINS": f"http://127.0.0.1:{api_port},http://localhost:5173",
            "DATA_DIR": str(data_dir),
            "WORKSPACES_DIR": str(workspaces_dir),
            "METRICS_SAMPLE_INTERVAL_SECONDS": "1",
            "NODE_HEARTBEAT_TIMEOUT_SECONDS": "5",
            "SANDBOX_MODE": "subprocess",
            "PYTHONPATH": str(REPO_ROOT),
        }
    )

    backend_log = tmp_path / "uvicorn.log"
    worker_log = tmp_path / "worker.log"

    backend_fh = backend_log.open("w", encoding="utf-8")
    worker_fh = worker_log.open("w", encoding="utf-8")

    backend_proc = subprocess.Popen(
        [
            PYTHON_BIN,
            "-m",
            "uvicorn",
            "backend.app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
            "--log-level",
            "warning",
        ],
        cwd=str(REPO_ROOT),
        env=backend_env,
        stdout=backend_fh,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )

    worker_proc: subprocess.Popen[str] | None = None

    try:
        # Wait for live backend health endpoint
        _wait_until(
            lambda: httpx.get(f"{base_url}/health", timeout=2.0).status_code == 200,
            timeout=20.0,
            desc="live uvicorn /health",
        )

        # Start live federated worker/node_agent.py
        worker_env = os.environ.copy()
        worker_env.update(
            {
                "CONTROL_PLANE_URL": base_url,
                "FEDERATION_TOKEN": fed_token,
                "NODE_NAME": "e2e-worker-node",
                "NODE_REGION": "local-e2e",
                "NODE_PROVIDER": "local-process",
                "NODE_MAX_BOTS": "5",
                "NODE_HEALTH_PORT": str(worker_health_port),
                "NODE_HEARTBEAT_INTERVAL_SECONDS": "1",
                "NODE_POLL_INTERVAL_SECONDS": "0.5",
                "WORKSPACES_DIR": str(worker_ws_dir),
                "PYTHONPATH": str(REPO_ROOT),
            }
        )
        worker_proc = subprocess.Popen(
            [PYTHON_BIN, "-m", "worker.node_agent"],
            cwd=str(REPO_ROOT),
            env=worker_env,
            stdout=worker_fh,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        _wait_until(
            lambda: httpx.get(f"http://127.0.0.1:{worker_health_port}/health", timeout=2.0).status_code
            == 200,
            timeout=15.0,
            desc="live worker /health",
        )

        with httpx.Client(base_url=base_url, timeout=15.0) as client:
            # --- Security Headers & Unauthenticated Guard ---
            health = client.get("/health")
            assert health.status_code == 200
            assert health.json()["version"] == "2.0.1"
            assert health.headers.get("x-content-type-options") == "nosniff"
            assert health.headers.get("x-frame-options") == "DENY"
            assert "default-src" in (health.headers.get("content-security-policy") or "")
            assert client.get("/api/bots").status_code == 401

            # --- Auth Bootstrap, TOTP 2FA, CSRF & RBAC ---
            bs = client.get("/api/auth/bootstrap-status")
            assert bs.status_code == 200
            assert bs.json() == {"has_users": False}

            reg = client.post(
                "/api/auth/register",
                json={"username": "e2e_admin", "password": "E2eAdminPass!2026"},
            )
            assert reg.status_code == 201, reg.text
            assert reg.json()["user"]["role"] == "admin"
            csrf_token = reg.json()["csrf_token"]
            admin_hdrs = {"X-CSRF-Token": csrf_token}

            # CSRF check without token
            assert client.post("/api/webhooks", json={}).status_code == 403

            # Setup + verify TOTP 2FA, logout, re-login enforcing TOTP
            totp_setup = client.post("/api/auth/totp/setup", headers=admin_hdrs)
            assert totp_setup.status_code == 200
            totp_secret = totp_setup.json()["secret"]
            totp_code = pyotp.TOTP(totp_secret).now()
            totp_verify = client.post(
                "/api/auth/totp/verify",
                json={"code": totp_code},
                headers=admin_hdrs,
            )
            assert totp_verify.status_code == 200
            assert totp_verify.json()["enabled"] is True

            assert client.post("/api/auth/logout", headers=admin_hdrs).status_code == 200
            assert client.get("/api/auth/me").status_code == 401

            no_totp = client.post(
                "/api/auth/login",
                json={"username": "e2e_admin", "password": "E2eAdminPass!2026"},
            )
            assert no_totp.status_code == 401
            assert no_totp.json()["code"] == "totp_required"

            relogin = client.post(
                "/api/auth/login",
                json={
                    "username": "e2e_admin",
                    "password": "E2eAdminPass!2026",
                    "totp_code": pyotp.TOTP(totp_secret).now(),
                },
            )
            assert relogin.status_code == 200, relogin.text
            admin_hdrs = {"X-CSRF-Token": relogin.json()["csrf_token"]}

            # Second user -> viewer RBAC check (use separate client to keep admin cookies intact)
            with httpx.Client(base_url=base_url, timeout=10.0) as viewer_client:
                v_reg = viewer_client.post(
                    "/api/auth/register",
                    json={"username": "e2e_viewer", "password": "ViewerPass!2026"},
                )
                assert v_reg.status_code == 201
                assert v_reg.json()["user"]["role"] == "viewer"
                v_hdrs = {"X-CSRF-Token": v_reg.json()["csrf_token"]}
                v_upload = viewer_client.post(
                    "/api/bots/upload",
                    files={"file": ("hb.ipynb", (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes(), "application/json")},
                    data={"name": "viewer-nope"},
                    headers=v_hdrs,
                )
                assert v_upload.status_code == 403

            # --- Path Traversal & SSRF Rejections ---
            trav = client.post(
                "/api/bots/upload",
                files={"file": ("../../etc/passwd.ipynb", (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes(), "application/json")},
                data={"name": "bad-path"},
                headers=admin_hdrs,
            )
            assert trav.status_code == 400

            ssrf_git = client.post(
                "/api/bots/import-git",
                json={"name": "imds-bot", "git_url": "http://169.254.169.254/latest/meta-data/"},
                headers=admin_hdrs,
            )
            assert ssrf_git.status_code == 400

            ssrf_hook = client.post(
                "/api/webhooks",
                json={"name": "local-hook", "provider": "http", "url": "http://127.0.0.1:9999/hook"},
                headers=admin_hdrs,
            )
            assert ssrf_hook.status_code == 400

            # --- Wait until live federated worker node is Online ---
            def _find_fed_node() -> dict[str, Any] | None:
                nodes = client.get("/api/nodes").json()
                for n in nodes:
                    if n["name"] == "e2e-worker-node" and n["status"] == "Online":
                        return n
                return None

            fed_node = _wait_until(_find_fed_node, timeout=15.0, desc="federated node Online")
            assert fed_node["provider"] == "local-process"

            # --- Feature 1: Upload Bots, AST Warnings, Encrypted Env Vars + Key Rotation, Versioning ---
            hb_bytes = (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes()
            crash_bytes = (FIXTURES_DIR / "crash_bot.ipynb").read_bytes()
            heavy_bytes = (FIXTURES_DIR / "heavy_load_bot.ipynb").read_bytes()

            up_hb = client.post(
                "/api/bots/upload",
                files={"file": ("heartbeat_bot.ipynb", hb_bytes, "application/json")},
                data={"name": "e2e-heartbeat", "description": "Live heartbeat E2E"},
                headers=admin_hdrs,
            )
            assert up_hb.status_code == 201, up_hb.text
            hb_bot = up_hb.json()
            hb_id = hb_bot["id"]

            # Upload risky v2 -> inspect AST warnings -> rollback to v1
            up_v2 = client.post(
                f"/api/bots/{hb_id}/versions",
                files={"file": ("risky_v2.ipynb", _build_risky_notebook_bytes(), "application/json")},
                data={"commit_message": "Risky probe v2"},
                headers=admin_hdrs,
            )
            assert up_v2.status_code == 201, up_v2.text
            v2_data = up_v2.json()
            assert v2_data["version_number"] == 2
            assert len(v2_data["ast_findings"]) >= 1

            vers = client.get(f"/api/bots/{hb_id}/versions").json()
            v1_id = next(v["id"] for v in vers if v["version_number"] == 1)
            rb = client.post(f"/api/bots/{hb_id}/versions/{v1_id}/rollback", headers=admin_hdrs)
            assert rb.status_code == 200
            assert rb.json()["version_number"] == 1

            # AES-256-GCM env vars: mask + reveal + master-key rotation
            env_set = client.put(
                f"/api/bots/{hb_id}/env",
                json={"key": "BOT_TOKEN_SECRET", "value": "e2e-synthetic-value-9988"},
                headers=admin_hdrs,
            )
            assert env_set.status_code == 200
            assert "9988" in env_set.json()["masked_value"]
            assert "synthetic" not in env_set.json()["masked_value"]

            # Set fast heartbeat interval for E2E speed
            client.put(
                f"/api/bots/{hb_id}/env",
                json={"key": "BOT_HEARTBEAT_INTERVAL", "value": "0.15"},
                headers=admin_hdrs,
            )

            rot = client.post(
                "/api/audit/rotate-master-key",
                json={"new_master_key": secrets.token_urlsafe(40), "confirm_phrase": "ROTATE"},
                headers=admin_hdrs,
            )
            assert rot.status_code == 200
            assert rot.json()["rotated_env_vars"] >= 2

            rev = client.post(f"/api/bots/{hb_id}/env/BOT_TOKEN_SECRET/reveal", headers=admin_hdrs)
            assert rev.status_code == 200
            assert rev.json()["value"] == "e2e-synthetic-value-9988"

            # --- Feature 3: Start Heartbeat Bot, Live WebSocket + SSE Logs, Cell Range, Schedule, Stop/Kill ---
            cookies_dict = {k: v for k, v in client.cookies.items()}

            start_hb = client.post(f"/api/bots/{hb_id}/start", headers=admin_hdrs)
            assert start_hb.status_code == 200, start_hb.text
            assert start_hb.json()["status"] == "Online"

            _wait_until(
                lambda: any(
                    "heartbeat tick=" in line["message"]
                    for line in client.get(f"/api/bots/{hb_id}/logs").json()
                ),
                timeout=10.0,
                desc="heartbeat log emission",
            )

            # Real WebSocket log stream
            ws_msgs = asyncio.run(
                _collect_ws_events(
                    f"{ws_base}/ws/bots/{hb_id}/logs",
                    cookies_dict,
                    expected_events={"log.line"},
                    timeout=6.0,
                )
            )
            assert any(m.get("event") == "log.line" for m in ws_msgs), ws_msgs

            # Real SSE log stream
            sse_lines = asyncio.run(
                _collect_sse_log_event(
                    f"{base_url}/api/bots/{hb_id}/logs/stream?since_id=0",
                    cookies_dict,
                    timeout=6.0,
                )
            )
            assert any("event: log.line" in ln for ln in sse_lines), sse_lines

            # Download raw logs
            dl = client.get(f"/api/bots/{hb_id}/logs/download")
            assert dl.status_code == 200
            assert "heartbeat tick=" in dl.text

            # Schedule CRUD
            sched = client.put(
                f"/api/bots/{hb_id}/schedule",
                json={"enabled": True, "interval_seconds": 300, "run_mode": "full"},
                headers=admin_hdrs,
            )
            assert sched.status_code == 200
            assert sched.json()["schedule_enabled"] is True
            client.put(
                f"/api/bots/{hb_id}/schedule",
                json={"enabled": False, "run_mode": "full"},
                headers=admin_hdrs,
            )

            # Graceful stop (SIGTERM)
            stop_hb = client.post(f"/api/bots/{hb_id}/stop", headers=admin_hdrs)
            assert stop_hb.status_code == 200
            assert stop_hb.json()["status"] == "Stopped"

            # Cell-range execution (cells 1..2 skip the while loop and exit 0)
            cell_run = client.post(
                f"/api/bots/{hb_id}/run-cells",
                json={"run_mode": "cell_range", "start_cell": 1, "end_cell": 2},
                headers=admin_hdrs,
            )
            assert cell_run.status_code == 200, cell_run.text
            _wait_until(
                lambda: client.get(f"/api/bots/{hb_id}").json()["status"] == "Stopped",
                timeout=10.0,
                desc="cell-range clean exit",
            )
            assert client.get(f"/api/bots/{hb_id}").json()["last_exit_code"] == 0

            # --- Feature 2: Heavy Load Bot Telemetry & Threshold Alerts ---
            up_heavy = client.post(
                "/api/bots/upload",
                files={"file": ("heavy_load_bot.ipynb", heavy_bytes, "application/json")},
                data={"name": "e2e-heavy"},
                headers=admin_hdrs,
            )
            assert up_heavy.status_code == 201
            heavy_id = up_heavy.json()["id"]
            client.put(
                f"/api/bots/{heavy_id}/env",
                json={"key": "BOT_HOLD_SEC", "value": "3.0"},
                headers=admin_hdrs,
            )
            rule = client.post(
                "/api/monitoring/alert-rules",
                json={
                    "name": "e2e-heavy-ram",
                    "target_type": "bot",
                    "target_id": heavy_id,
                    "metric": "ram_mb",
                    "threshold": 20.0,
                    "duration_seconds": 0,
                },
                headers=admin_hdrs,
            )
            assert rule.status_code == 201
            client.post(f"/api/bots/{heavy_id}/start", headers=admin_hdrs)

            _wait_until(
                lambda: len(
                    client.get(f"/api/monitoring/metrics?scope=bot&target_id={heavy_id}").json()
                )
                >= 1,
                timeout=10.0,
                desc="heavy bot telemetry sample",
            )
            bot_samples = client.get(
                f"/api/monitoring/metrics?scope=bot&target_id={heavy_id}"
            ).json()
            assert max(s["ram_mb"] for s in bot_samples) > 15.0

            ov = client.get("/api/monitoring/overview").json()
            assert ov["bots_total"] >= 2
            assert ov["nodes_total"] >= 2

            # Force kill heavy bot (SIGKILL)
            kill_heavy = client.post(f"/api/bots/{heavy_id}/kill", headers=admin_hdrs)
            assert kill_heavy.status_code == 200
            assert kill_heavy.json()["status"] == "Stopped"

            # --- Feature 4: Crash Bot Auto-Restart, Incidents, Uptime & Federated Failover ---
            up_crash = client.post(
                "/api/bots/upload",
                files={"file": ("crash_bot.ipynb", crash_bytes, "application/json")},
                data={"name": "e2e-crash"},
                headers=admin_hdrs,
            )
            assert up_crash.status_code == 201
            crash_id = up_crash.json()["id"]
            client.patch(
                f"/api/bots/{crash_id}/policy",
                json={
                    "restart_policy": "on-failure",
                    "max_restarts": 1,
                    "backoff_base_seconds": 0.25,
                    "backoff_max_seconds": 1.0,
                },
                headers=admin_hdrs,
            )
            client.post(f"/api/bots/{crash_id}/start", headers=admin_hdrs)

            _wait_until(
                lambda: (
                    (b := client.get(f"/api/bots/{crash_id}").json())["status"] == "Crashed"
                    and b["restart_count"] >= 1
                ),
                timeout=15.0,
                desc="crash_bot restart then Crashed state",
            )
            crash_bot = client.get(f"/api/bots/{crash_id}").json()
            assert crash_bot["last_exit_code"] == 1
            assert crash_bot["uptime"]["total_checks"] >= 1

            incidents = client.get("/api/monitoring/incidents?status=open").json()
            assert any(inc["target_id"] == crash_id for inc in incidents)

            # Assign heartbeat_bot onto live federated worker node, verify execution + failover
            client.patch(
                f"/api/bots/{hb_id}/policy",
                json={"preferred_node_id": fed_node["id"]},
                headers=admin_hdrs,
            )
            start_fed = client.post(
                f"/api/bots/{hb_id}/start",
                json={"run_mode": "full", "node_id": fed_node["id"]},
                headers=admin_hdrs,
            )
            assert start_fed.status_code == 200

            _wait_until(
                lambda: client.get(f"/api/bots/{hb_id}").json()["status"] == "Online",
                timeout=15.0,
                desc="bot Online on federated node",
            )
            # Confirm federated worker health endpoint reports active bot
            _wait_until(
                lambda: httpx.get(
                    f"http://127.0.0.1:{worker_health_port}/health", timeout=2.0
                ).json()["active_bots"]
                >= 1,
                timeout=10.0,
                desc="federated worker active_bots >= 1",
            )

            # Simulate sudden worker outage (SIGKILL) and verify failover reassignment
            os.killpg(os.getpgid(worker_proc.pid), signal.SIGKILL)
            worker_proc.wait(timeout=5)
            worker_proc = None

            _wait_until(
                lambda: any(
                    n["id"] == fed_node["id"] and n["status"] == "Offline"
                    for n in client.get("/api/nodes").json()
                ),
                timeout=15.0,
                desc="stale federated node marked Offline + failover",
            )
            _wait_until(
                lambda: client.get(f"/api/bots/{hb_id}").json()["assigned_node_id"]
                != fed_node["id"],
                timeout=10.0,
                desc="bot failover reassigned away from dead node",
            )
            client.post(f"/api/bots/{hb_id}/stop", headers=admin_hdrs)

            # Verify per-bot access policy persistence & live BotAccessPolicy.from_env() injection
            acc_resp = client.put(
                f"/api/bots/{hb_id}/access",
                json={
                    "access_mode": "allowlist",
                    "allowed_users": ["1001", "@Alice"],
                    "blocked_users": ["999"],
                    "access_denied_message": "Allowlisted only.",
                },
                headers=admin_hdrs,
            )
            assert acc_resp.status_code == 200, acc_resp.text
            assert acc_resp.json()["allowed_users"] == ["1001", "@alice"]
            tg_info = client.get(f"/api/bots/{hb_id}/telegram/info")
            assert tg_info.status_code == 200
            assert tg_info.json()["configured"] is False

            policy_nb = {
                "nbformat": 4,
                "nbformat_minor": 5,
                "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}},
                "cells": [
                    {
                        "cell_type": "code",
                        "id": "policy-check",
                        "metadata": {},
                        "execution_count": None,
                        "outputs": [],
                        "source": [
                            "from worker.telegram_sdk import BotAccessPolicy\n",
                            "p = BotAccessPolicy.from_env()\n",
                            "print(f'POLICY_CHECK mode={p.mode} alice={p.is_allowed(username=\"alice\")} bob={p.is_allowed(username=\"bob\")}', flush=True)\n",
                        ],
                    }
                ],
            }
            up_pol = client.post(
                "/api/bots/upload",
                files={"file": ("policy_probe.ipynb", json.dumps(policy_nb).encode("utf-8"), "application/json")},
                data={"name": "e2e-policy-probe"},
                headers=admin_hdrs,
            )
            assert up_pol.status_code == 201, up_pol.text
            pol_id = up_pol.json()["id"]
            assert client.put(
                f"/api/bots/{pol_id}/access",
                json={"access_mode": "allowlist", "allowed_users": ["@Alice"], "blocked_users": []},
                headers=admin_hdrs,
            ).status_code == 200
            assert client.post(f"/api/bots/{pol_id}/start", headers=admin_hdrs).status_code == 200
            _wait_until(
                lambda: any(
                    "POLICY_CHECK mode=allowlist alice=True bob=False" in ln["message"]
                    for ln in client.get(f"/api/bots/{pol_id}/logs").json()
                ),
                timeout=10.0,
                desc="BotAccessPolicy.from_env inside live runner",
            )

            # Verify immutable hash-chained audit trail
            audit_verify = client.get("/api/audit/verify").json()
            assert audit_verify["valid"] is True, audit_verify
            assert audit_verify["total_entries"] >= 8

            assert _count_zombie_children() == 0
    finally:
        if worker_proc is not None:
            _terminate_proc_group(worker_proc)
        _terminate_proc_group(backend_proc)
        backend_fh.close()
        worker_fh.close()
