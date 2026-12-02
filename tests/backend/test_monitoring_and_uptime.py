"""Tests for Feature 2 (CPU/RAM/disk/net telemetry & alerts) and Feature 4 (uptime %, webhooks, SSE/WS)."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.db import get_session_factory
from backend.app.models import UptimeCheck

from backend_test_helpers import FIXTURES_DIR, register_and_login_admin


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = predicate()
        if res:
            return res
        time.sleep(interval)
    return None


def test_heavy_load_per_bot_telemetry_and_threshold_alerts(client: TestClient) -> None:
    hdrs, _ = register_and_login_admin(client)
    heavy_bytes = (FIXTURES_DIR / "heavy_load_bot.ipynb").read_bytes()

    up = client.post(
        "/api/bots/upload",
        files={"file": ("heavy_load_bot.ipynb", heavy_bytes, "application/json")},
        data={"name": "heavy-telemetry-bot"},
        headers=hdrs,
    )
    assert up.status_code == 201
    bot_id = up.json()["id"]

    # Keep bot alive with 48MB allocation so psutil samples its RSS
    client.put(
        f"/api/bots/{bot_id}/env",
        json={"key": "BOT_ALLOC_MB", "value": "48"},
        headers=hdrs,
    )
    client.put(
        f"/api/bots/{bot_id}/env",
        json={"key": "BOT_MATRIX_SIZE", "value": "30"},
        headers=hdrs,
    )
    client.put(
        f"/api/bots/{bot_id}/env",
        json={"key": "BOT_KEEP_ALIVE", "value": "1"},
        headers=hdrs,
    )

    # Create a low RAM threshold alert rule (20 MB) to verify threshold alerting triggers cleanly
    rule_resp = client.post(
        "/api/monitoring/alert-rules",
        json={
            "name": "Bot RSS > 20MB",
            "target_type": "bot",
            "target_id": bot_id,
            "metric": "ram_mb",
            "threshold": 20.0,
            "duration_seconds": 0,
            "enabled": True,
        },
        headers=hdrs,
    )
    assert rule_resp.status_code == 201

    client.post(f"/api/bots/{bot_id}/start", headers=hdrs)

    # Wait for background telemetry loop (interval=1s in test_settings) to record bot MetricSample
    samples = _wait_until(
        lambda: (
            rows
            if (
                rows := client.get(
                    "/api/monitoring/metrics",
                    params={"scope": "bot", "target_id": bot_id},
                ).json()
            )
            and any(r["ram_mb"] >= 35.0 for r in rows)
            else None
        ),
        timeout=8.0,
    )
    assert samples is not None, "Expected psutil per-bot RAM >= 35MB in MetricSample"

    # Verify threshold alert opened an incident
    incidents = client.get("/api/monitoring/incidents", params={"status": "open"}).json()
    assert any(i["target_type"] == "threshold" and i["target_id"] == bot_id for i in incidents)

    # Verify overview aggregates host + bot metrics
    ov = client.get("/api/monitoring/overview").json()
    assert ov["bots_total"] == 1
    assert ov["bots_online"] == 1
    assert ov["host_ram_total_mb"] > 0

    # Verify global WebSocket delivers live events
    with client.websocket_connect("/ws/events") as ws:
        ev = ws.receive_json()
        assert "event" in ev

    client.post(f"/api/bots/{bot_id}/stop", headers=hdrs)


def test_uptime_24h_7d_30d_calculation(client: TestClient) -> None:
    hdrs, _ = register_and_login_admin(client)
    hb_bytes = (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes()
    up = client.post(
        "/api/bots/upload",
        files={"file": ("heartbeat_bot.ipynb", hb_bytes, "application/json")},
        data={"name": "uptime-math-bot"},
        headers=hdrs,
    )
    bot_id = up.json()["id"]

    # Seed deterministic UptimeChecks across 24h, 7d, 30d windows
    now = datetime.now(timezone.utc)

    async def _seed() -> None:
        sf = get_session_factory()
        async with sf() as session:
            # 2 checks in last 24h: 1 up, 1 down => 50%
            session.add(
                UptimeCheck(
                    target_type="bot",
                    target_id=bot_id,
                    status="Online",
                    is_up=True,
                    checked_at=now - timedelta(hours=2),
                )
            )
            session.add(
                UptimeCheck(
                    target_type="bot",
                    target_id=bot_id,
                    status="Crashed",
                    is_up=False,
                    checked_at=now - timedelta(hours=1),
                )
            )
            # 2 more checks 3 days ago (in 7d, outside 24h): both up => 7d = 3/4 = 75%
            for d in (2, 3):
                session.add(
                    UptimeCheck(
                        target_type="bot",
                        target_id=bot_id,
                        status="Online",
                        is_up=True,
                        checked_at=now - timedelta(days=d),
                    )
                )
            # 1 more check 20 days ago (in 30d, outside 7d): up => 30d = 4/5 = 80%
            session.add(
                UptimeCheck(
                    target_type="bot",
                    target_id=bot_id,
                    status="Online",
                    is_up=True,
                    checked_at=now - timedelta(days=20),
                )
            )
            await session.commit()

    asyncio.run(_seed())

    uptime = client.get(f"/api/monitoring/uptime/bot/{bot_id}").json()
    assert uptime["total_checks"] == 5
    assert uptime["uptime_24h"] == 50.0
    assert uptime["uptime_7d"] == 75.0
    assert uptime["uptime_30d"] == 80.0
