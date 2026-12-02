"""Continuous uptime tracking, 24h/7d/30d uptime math, incidents, and node failover."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Bot, Incident, NodeJob, UptimeCheck, WorkerNode
from ..schemas import UptimeSummary
from .events import EventBus

logger = logging.getLogger(__name__)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


async def record_uptime_check(
    session: AsyncSession,
    target_type: str,
    target_id: str,
    status: str,
    is_up: bool,
    latency_ms: float = 0.0,
    checked_at: datetime | None = None,
) -> UptimeCheck:
    """Persist a single heartbeat/uptime check record."""
    check = UptimeCheck(
        target_type=target_type,
        target_id=target_id,
        status=status,
        is_up=is_up,
        latency_ms=round(latency_ms, 2),
        checked_at=checked_at or datetime.now(timezone.utc),
    )
    session.add(check)
    return check


async def calculate_uptime_summary(
    session: AsyncSession,
    target_type: str,
    target_id: str,
    now: datetime | None = None,
) -> UptimeSummary:
    """Calculate 24h, 7d, and 30d uptime percentages from recorded checks."""
    now = now or datetime.now(timezone.utc)
    cutoff_30d = now - timedelta(days=30)
    cutoff_7d = now - timedelta(days=7)
    cutoff_24h = now - timedelta(hours=24)

    res = await session.execute(
        select(UptimeCheck)
        .where(
            UptimeCheck.target_type == target_type,
            UptimeCheck.target_id == target_id,
            UptimeCheck.checked_at >= cutoff_30d,
        )
        .order_by(UptimeCheck.checked_at.asc())
    )
    checks = list(res.scalars().all())
    if not checks:
        return UptimeSummary(uptime_24h=100.0, uptime_7d=100.0, uptime_30d=100.0, total_checks=0)

    def _pct(items: list[UptimeCheck]) -> float:
        if not items:
            return 100.0
        up_count = sum(1 for c in items if c.is_up)
        return round((up_count / len(items)) * 100.0, 2)

    checks_24h = [c for c in checks if (_ensure_utc(c.checked_at) or now) >= cutoff_24h]
    checks_7d = [c for c in checks if (_ensure_utc(c.checked_at) or now) >= cutoff_7d]

    return UptimeSummary(
        uptime_24h=_pct(checks_24h),
        uptime_7d=_pct(checks_7d),
        uptime_30d=_pct(checks),
        total_checks=len(checks),
    )


async def open_incident(
    session: AsyncSession,
    target_type: str,
    target_id: str,
    target_name: str,
    severity: str,
    title: str,
    detail: str,
    explanation: str = "",
    exit_code: int | None = None,
) -> tuple[Incident, bool]:
    """Create an open incident unless an identical open incident already exists."""
    existing_res = await session.execute(
        select(Incident).where(
            Incident.target_type == target_type,
            Incident.target_id == target_id,
            Incident.title == title,
            Incident.status == "open",
        )
    )
    existing = existing_res.scalar_one_or_none()
    if existing is not None:
        return existing, False

    incident = Incident(
        target_type=target_type,
        target_id=target_id,
        target_name=target_name,
        severity=severity,
        title=title,
        detail=detail,
        explanation=explanation,
        exit_code=exit_code,
        status="open",
        started_at=datetime.now(timezone.utc),
    )
    session.add(incident)
    await session.flush()
    return incident, True


async def resolve_open_incidents(
    session: AsyncSession,
    target_type: str,
    target_id: str,
    title_prefix: str | None = None,
) -> int:
    """Resolve open incidents for a target once it recovers."""
    stmt = select(Incident).where(
        Incident.target_type == target_type,
        Incident.target_id == target_id,
        Incident.status == "open",
    )
    if title_prefix:
        stmt = stmt.where(Incident.title.startswith(title_prefix))
    res = await session.execute(stmt)
    rows = list(res.scalars().all())
    now = datetime.now(timezone.utc)
    for inc in rows:
        inc.status = "resolved"
        inc.resolved_at = now
    return len(rows)


async def select_healthy_node(
    session: AsyncSession,
    exclude_node_id: str | None = None,
    preferred_node_id: str | None = None,
) -> WorkerNode | None:
    """Pick the healthiest online worker node with available bot capacity."""
    res = await session.execute(select(WorkerNode).where(WorkerNode.status == "Online"))
    candidates = [
        n
        for n in res.scalars().all()
        if n.id != exclude_node_id and n.active_bots < max(n.max_bots, 1)
    ]
    if not candidates:
        return None
    if preferred_node_id:
        for c in candidates:
            if c.id == preferred_node_id:
                return c
    # Prefer lowest load ratio, breaking ties by non-local federated primary first or local fallback
    candidates.sort(key=lambda n: (n.active_bots / max(n.max_bots, 1), n.cpu_percent))
    return candidates[0]


async def check_stale_nodes_and_failover(
    session: AsyncSession,
    local_node_id: str,
    heartbeat_timeout_seconds: int,
    event_bus: EventBus,
    webhook_dispatcher: Any = None,
    local_supervisor: Any = None,
) -> list[dict[str, Any]]:
    """Mark stale federated nodes Offline and fail over their running bots to healthy nodes."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=heartbeat_timeout_seconds)

    nodes_res = await session.execute(select(WorkerNode))
    nodes = list(nodes_res.scalars().all())
    failovers: list[dict[str, Any]] = []

    for node in nodes:
        if node.id == local_node_id:
            await record_uptime_check(session, "node", node.id, node.status, True, latency_ms=1.0)
            continue

        last_hb = _ensure_utc(node.last_heartbeat_at)
        is_stale = last_hb is None or last_hb < cutoff
        if is_stale and node.status != "Offline":
            node.status = "Offline"
            await record_uptime_check(session, "node", node.id, "Offline", False, latency_ms=0.0)
            inc, created = await open_incident(
                session=session,
                target_type="node",
                target_id=node.id,
                target_name=node.name,
                severity="critical",
                title=f"Worker node '{node.name}' offline",
                detail=(
                    f"Node '{node.name}' ({node.provider}/{node.region}) missed heartbeats for "
                    f">{heartbeat_timeout_seconds}s."
                ),
                explanation=(
                    "The federated worker node stopped sending periodic heartbeats (likely due to "
                    "network interruption or free-tier container sleep). Running bots are being "
                    "reassigned to healthy nodes."
                ),
            )
            await event_bus.publish(
                "global:status",
                "node.offline",
                {"node_id": node.id, "node_name": node.name, "incident_id": inc.id},
            )
            if created and webhook_dispatcher is not None:
                await webhook_dispatcher.dispatch(
                    session,
                    "node.offline",
                    {
                        "title": inc.title,
                        "detail": inc.detail,
                        "node_id": node.id,
                        "node_name": node.name,
                    },
                )

            # Reassign all active bots from the offline node
            bots_res = await session.execute(
                select(Bot).where(
                    Bot.assigned_node_id == node.id,
                    Bot.desired_state == "running",
                )
            )
            for bot in bots_res.scalars().all():
                replacement = await select_healthy_node(session, exclude_node_id=node.id)
                if replacement is None:
                    bot.status = "Crashed"
                    bot.last_error = f"Assigned node '{node.name}' offline and no standby node available."
                    bot.last_error_explanation = (
                        "The worker hosting this bot went offline and no other healthy worker node "
                        "has free capacity."
                    )
                    continue

                old_node_name = node.name
                bot.assigned_node_id = replacement.id
                bot.status = "Degraded/Restarting"
                bot.pid = None

                if replacement.id == local_node_id and local_supervisor is not None:
                    await local_supervisor.schedule_start(bot.id)
                else:
                    session.add(
                        NodeJob(
                            bot_id=bot.id,
                            node_id=replacement.id,
                            version_id=bot.active_version_id,
                            action="start",
                            start_cell=bot.start_cell,
                            end_cell=bot.end_cell,
                            status="pending",
                            payload={
                                "reason": "failover",
                                "from_node": old_node_name,
                            },
                        )
                    )

                event_payload = {
                    "bot_id": bot.id,
                    "bot_name": bot.name,
                    "from_node_id": node.id,
                    "from_node_name": old_node_name,
                    "to_node_id": replacement.id,
                    "to_node_name": replacement.name,
                }
                failovers.append(event_payload)
                await event_bus.publish("global:status", "failover.triggered", event_payload)
                if webhook_dispatcher is not None:
                    await webhook_dispatcher.dispatch(
                        session,
                        "failover.triggered",
                        {
                            "title": f"Failover triggered for bot '{bot.name}'",
                            "detail": (
                                f"Reassigned '{bot.name}' from offline node '{old_node_name}' "
                                f"to healthy node '{replacement.name}'."
                            ),
                            **event_payload,
                        },
                    )
        else:
            await record_uptime_check(
                session,
                "node",
                node.id,
                node.status,
                node.status == "Online",
                latency_ms=5.0 if node.status == "Online" else 0.0,
            )

    # Also record periodic uptime ticks for all bots that have desired_state == 'running' or recently checked
    bots_res = await session.execute(select(Bot))
    for bot in bots_res.scalars().all():
        if bot.desired_state == "running" or bot.status in {
            "Online",
            "Starting",
            "Degraded/Restarting",
            "Crashed",
        }:
            is_up = bot.status in {"Online", "Starting"}
            await record_uptime_check(session, "bot", bot.id, bot.status, is_up, latency_ms=2.0 if is_up else 0.0)

    await session.commit()
    return failovers
