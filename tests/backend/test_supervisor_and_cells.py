"""Tests for real .ipynb supervisor execution, venv isolation, cell ranges, crashes, backoff, and zero zombies."""

from __future__ import annotations

import time
from pathlib import Path

import psutil
from fastapi.testclient import TestClient

from backend_test_helpers import FIXTURES_DIR, build_ipynb_bytes, register_and_login_admin


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = predicate()
        if res:
            return res
        time.sleep(interval)
    return None


def test_heartbeat_bot_venv_logs_ws_graceful_stop_and_zero_zombies(
    client: TestClient, test_settings
) -> None:
    hdrs, _ = register_and_login_admin(client)
    hb_bytes = (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes()

    up = client.post(
        "/api/bots/upload",
        files={"file": ("heartbeat_bot.ipynb", hb_bytes, "application/json")},
        data={"name": "hb-live-bot"},
        headers=hdrs,
    )
    assert up.status_code == 201, up.text
    bot_id = up.json()["id"]

    # Configure fast heartbeat interval for snappy test execution
    client.put(
        f"/api/bots/{bot_id}/env",
        json={"key": "BOT_HEARTBEAT_INTERVAL", "value": "0.2"},
        headers=hdrs,
    )

    start_resp = client.post(f"/api/bots/{bot_id}/start", headers=hdrs)
    assert start_resp.status_code == 200, start_resp.text
    pid = start_resp.json()["pid"]
    assert pid and pid > 0

    # Verify isolated per-bot venv created inside workspaces/<bot_id>/venv
    venv_python = Path(test_settings.workspaces_dir) / bot_id / "venv" / "bin" / "python"
    assert venv_python.exists()

    # Wait for real heartbeat logs in DB
    logs = _wait_until(
        lambda: (
            rows
            if len(
                rows := client.get(
                    f"/api/bots/{bot_id}/logs", params={"q": "heartbeat"}
                ).json()
            )
            >= 2
            else None
        ),
        timeout=8.0,
    )
    assert logs is not None, "Expected heartbeat log lines from running notebook"
    assert any("heartbeat tick=" in r["message"] for r in logs)

    # Verify WebSocket log stream pushes tail & live lines
    with client.websocket_connect(f"/ws/bots/{bot_id}/logs") as ws:
        msg = ws.receive_json()
        assert msg["event"] == "log.line"

    # Verify log download returns text/plain attachment
    dl = client.get(f"/api/bots/{bot_id}/logs/download")
    assert dl.status_code == 200
    assert "heartbeat tick=" in dl.text

    # Graceful SIGTERM stop -> handled cleanly, exit code 0, zero zombies
    stop_resp = client.post(f"/api/bots/{bot_id}/stop", headers=hdrs)
    assert stop_resp.status_code == 200
    assert stop_resp.json()["status"] == "Stopped"
    assert stop_resp.json()["pid"] is None
    assert not psutil.pid_exists(pid)

    all_logs = client.get(f"/api/bots/{bot_id}/logs").json()
    assert any("SIGTERM" in r["message"] for r in all_logs)

    # Ensure zero zombie children in current process
    me = psutil.Process()
    zombies = [c for c in me.children(recursive=True) if c.status() == psutil.STATUS_ZOMBIE]
    assert len(zombies) == 0


def test_cell_range_execution_and_safe_pip_extraction(client: TestClient) -> None:
    hdrs, _ = register_and_login_admin(client)
    hb_bytes = (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes()

    up = client.post(
        "/api/bots/upload",
        files={"file": ("heartbeat_bot.ipynb", hb_bytes, "application/json")},
        data={"name": "cell-slice-bot"},
        headers=hdrs,
    )
    assert up.status_code == 201
    bot_id = up.json()["id"]

    # Run only cells 1..2 (skips cell 3 infinite heartbeat loop!)
    run_resp = client.post(
        f"/api/bots/{bot_id}/run-cells",
        json={"run_mode": "cell_range", "start_cell": 1, "end_cell": 2},
        headers=hdrs,
    )
    assert run_resp.status_code == 200, run_resp.text

    stopped = _wait_until(
        lambda: (
            b
            if (b := client.get(f"/api/bots/{bot_id}").json())["status"] == "Stopped"
            else None
        ),
        timeout=5.0,
    )
    assert stopped is not None
    assert stopped["last_exit_code"] == 0
    logs = client.get(f"/api/bots/{bot_id}/logs").json()
    assert any("started pid=" in r["message"] for r in logs)
    assert not any("heartbeat tick=" in r["message"] for r in logs)

    # Test blocking unsafe shell magics while extracting safe cells
    magic_nb = build_ipynb_bytes(
        ["!rm -rf /tmp/fake && echo hacked\nprint('safe_line_ran')"]
    )
    up2 = client.post(
        "/api/bots/upload",
        files={"file": ("magic_test.ipynb", magic_nb, "application/json")},
        data={"name": "magic-guard-bot"},
        headers=hdrs,
    )
    assert up2.status_code == 201
    m_bot_id = up2.json()["id"]
    client.post(f"/api/bots/{m_bot_id}/start", headers=hdrs)
    m_done = _wait_until(
        lambda: (
            b
            if (b := client.get(f"/api/bots/{m_bot_id}").json())["status"] == "Stopped"
            else None
        ),
        timeout=5.0,
    )
    assert m_done is not None
    m_logs = client.get(f"/api/bots/{m_bot_id}/logs").json()
    assert any("safe_line_ran" in r["message"] for r in m_logs)
    assert any("blocked" in r["message"].lower() for r in m_logs)


def test_crash_bot_backoff_restart_incident_and_force_kill(client: TestClient) -> None:
    hdrs, _ = register_and_login_admin(client)
    crash_bytes = (FIXTURES_DIR / "crash_bot.ipynb").read_bytes()

    up = client.post(
        "/api/bots/upload",
        files={"file": ("crash_bot.ipynb", crash_bytes, "application/json")},
        data={"name": "crash-test-bot"},
        headers=hdrs,
    )
    assert up.status_code == 201
    bot_id = up.json()["id"]

    # Configure fast backoff with max_restarts=1
    pol = client.patch(
        f"/api/bots/{bot_id}/policy",
        json={
            "restart_policy": "on-failure",
            "max_restarts": 1,
            "backoff_base_seconds": 0.25,
            "backoff_max_seconds": 1.0,
        },
        headers=hdrs,
    )
    assert pol.status_code == 200, pol.text
    env_resp = client.put(
        f"/api/bots/{bot_id}/env",
        json={"key": "BOT_CRASH_DELAY", "value": "0.02"},
        headers=hdrs,
    )
    assert env_resp.status_code == 200, env_resp.text

    client.post(f"/api/bots/{bot_id}/start", headers=hdrs)

    crashed = _wait_until(
        lambda: (
            b
            if (b := client.get(f"/api/bots/{bot_id}").json())["status"] == "Crashed"
            else None
        ),
        timeout=10.0,
    )
    assert crashed is not None
    assert crashed["restart_count"] == 1
    assert crashed["last_exit_code"] == 1
    assert "divide by zero" in (crashed["last_error_explanation"] or "").lower()

    incidents = client.get("/api/monitoring/incidents").json()
    assert any(i["target_id"] == bot_id and i["exit_code"] == 1 for i in incidents)

    # Test schedule configuration + force kill on heartbeat bot
    hb_bytes = (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes()
    hb_up = client.post(
        "/api/bots/upload",
        files={"file": ("heartbeat_bot.ipynb", hb_bytes, "application/json")},
        data={"name": "kill-sched-bot"},
        headers=hdrs,
    )
    kb_id = hb_up.json()["id"]
    sched = client.put(
        f"/api/bots/{kb_id}/schedule",
        json={"enabled": True, "cron": "*/5 * * * *", "run_mode": "full"},
        headers=hdrs,
    )
    assert sched.status_code == 200
    assert sched.json()["schedule_enabled"] is True
    assert sched.json()["next_run_at"] is not None

    s_resp = client.post(f"/api/bots/{kb_id}/start", headers=hdrs)
    k_pid = s_resp.json()["pid"]
    kill_resp = client.post(f"/api/bots/{kb_id}/kill", headers=hdrs)
    assert kill_resp.status_code == 200
    assert kill_resp.json()["status"] == "Stopped"
    assert not psutil.pid_exists(k_pid)
