"""Tests for federated worker node registration, heartbeats, job execution, and automatic failover."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiosqlite
import httpx
import uvicorn

from backend.app.main import create_app
from worker.node_agent import NodeAgent

from backend_test_helpers import FIXTURES_DIR, make_test_settings


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_federated_node_execution_and_failover_reassignment(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path, node_heartbeat_timeout_seconds=5)
    app = create_app(settings)
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        # Wait until live uvicorn health endpoint responds
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                r = httpx.get(f"{base_url}/health", timeout=1.0)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            # 1. Invalid federation token rejected
            bad_reg = client.post(
                "/api/nodes/register",
                json={"name": "bad-node"},
                headers={"X-Federation-Token": "wrong-token"},
            )
            assert bad_reg.status_code == 401

            # 2. Register admin & upload heartbeat_bot.ipynb
            reg = client.post(
                "/api/auth/register",
                json={"username": "fed_admin", "password": "FedAdminPass123!"},
            )
            assert reg.status_code == 201
            csrf = reg.json()["csrf_token"]
            hdrs = {"X-CSRF-Token": csrf}

            hb_bytes = (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes()

            async def _exercise_federation_and_failover() -> None:
                # Start two worker NodeAgents: worker-a (standby 1) and worker-b (standby 2)
                agent_a = NodeAgent(
                    control_plane_url=base_url,
                    federation_token=settings.federation_token,
                    node_name="oracle-standby-a",
                    region="us-ashburn-1",
                    provider="oracle",
                    max_bots=5,
                    workspaces_dir=tmp_path / "ws_a",
                    health_port=None,
                )
                agent_b = NodeAgent(
                    control_plane_url=base_url,
                    federation_token=settings.federation_token,
                    node_name="koyeb-standby-b",
                    region="eu-frankfurt",
                    provider="koyeb",
                    max_bots=5,
                    workspaces_dir=tmp_path / "ws_b",
                    health_port=None,
                )

                async with httpx.AsyncClient(timeout=10.0) as aclient:
                    node_a_id = await agent_a.register(aclient)
                    node_b_id = await agent_b.register(aclient)
                    await agent_a.send_heartbeat(aclient)
                    await agent_b.send_heartbeat(aclient)

                    # Upload bot assigned explicitly to worker A
                    up = client.post(
                        "/api/bots/upload",
                        files={"file": ("heartbeat_bot.ipynb", hb_bytes, "application/json")},
                        data={"name": "fed-bot", "preferred_node_id": node_a_id},
                        headers=hdrs,
                    )
                    assert up.status_code == 201, up.text
                    bot_id = up.json()["id"]

                    client.put(
                        f"/api/bots/{bot_id}/env",
                        json={"key": "BOT_HEARTBEAT_INTERVAL", "value": "0.2"},
                        headers=hdrs,
                    )

                    # Start bot -> dispatched to node_a
                    st = client.post(
                        f"/api/bots/{bot_id}/start",
                        json={"run_mode": "full", "node_id": node_a_id},
                        headers=hdrs,
                    )
                    assert st.status_code == 200
                    assert st.json()["assigned_node_id"] == node_a_id

                    # Agent A polls and launches the bot!
                    processed = await agent_a.poll_and_process_once(aclient)
                    assert processed == 1
                    assert bot_id in agent_a.running_bots
                    await asyncio.sleep(0.8)

                    # Verify bot became Online on control plane & logs arrived
                    bot_state = client.get(f"/api/bots/{bot_id}").json()
                    assert bot_state["status"] == "Online"
                    logs = client.get(f"/api/bots/{bot_id}/logs").json()
                    assert any("heartbeat tick=" in row["message"] for row in logs)

                    # Stop local bot on Agent A before simulating A going dark/offline
                    await agent_a.stop_bot(bot_id, force=False)

                    # Simulate Node A missing heartbeats for > timeout via dedicated SQLite conn
                    db_path = tmp_path / "data" / "test.db"
                    stale_ts = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
                    async with aiosqlite.connect(db_path) as conn:
                        await conn.execute(
                            "UPDATE worker_nodes SET last_heartbeat_at = ? WHERE id = ?",
                            (stale_ts, node_a_id),
                        )
                        await conn.execute(
                            "UPDATE bots SET status = 'Online', desired_state = 'running', assigned_node_id = ? WHERE id = ?",
                            (node_a_id, bot_id),
                        )
                        await conn.commit()

                    # Keep Agent B fresh
                    await agent_b.send_heartbeat(aclient)

                    # Trigger reconciliation from machine client (no browser cookies -> X-Federation-Token)
                    rec = await aclient.post(
                        f"{base_url}/api/nodes/reconcile",
                        headers={"X-Federation-Token": settings.federation_token},
                    )
                    assert rec.status_code == 200, rec.text
                    failovers = rec.json()["failovers"]
                    assert len(failovers) == 1
                    assert failovers[0]["bot_id"] == bot_id
                    assert failovers[0]["from_node_id"] == node_a_id
                    reassigned_node_id = failovers[0]["to_node_id"]
                    assert reassigned_node_id != node_a_id

                    # Verify reassigned bot comes back Online cleanly (on Agent B or local node)
                    if reassigned_node_id == node_b_id:
                        p_b = await agent_b.poll_and_process_once(aclient)
                        assert p_b == 1
                    for _ in range(30):
                        if client.get(f"/api/bots/{bot_id}").json()["status"] == "Online":
                            break
                        await asyncio.sleep(0.15)
                    assert client.get(f"/api/bots/{bot_id}").json()["status"] == "Online"
                    if reassigned_node_id == node_b_id:
                        await agent_b.stop_bot(bot_id, force=False)

                    # Clean stop on control plane
                    client.post(f"/api/bots/{bot_id}/stop", headers=hdrs)

            asyncio.run(_exercise_federation_and_failover())
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
