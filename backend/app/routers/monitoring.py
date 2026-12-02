"""Server monitoring, time-series metrics, incidents, alert rules, uptime, and real-time streams."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterable
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from sqlalchemy import select

from ..deps import (
    DbDep,
    OperatorUserDep,
    RuntimeDep,
    ViewerUserDep,
    authenticate_websocket,
    client_ip_from_request,
)
from ..models import AlertRule, Bot, Incident, MetricSample, WorkerNode
from ..schemas import (
    AlertRuleCreateRequest,
    AlertRuleResponse,
    BotResponse,
    IncidentResponse,
    MetricSampleResponse,
    MonitoringOverviewResponse,
    NodeResponse,
    UptimeSummary,
)
from ..services.audit_service import append_audit_log
from ..services.errors import ApiError
from ..services.uptime import calculate_uptime_summary
from .bots import serialize_bot

router = APIRouter(prefix="/api/monitoring", tags=["monitoring"])
ws_router = APIRouter(tags=["ws-events"])


async def _serialize_node(db: DbDep, node: WorkerNode) -> NodeResponse:
    out = NodeResponse.model_validate(node)
    out.uptime = await calculate_uptime_summary(db, "node", node.id)
    return out


@router.get("/overview", response_model=MonitoringOverviewResponse)
async def get_overview(
    _user: ViewerUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> MonitoringOverviewResponse:
    """Single-shot overview powering the 3 core dashboard questions (bots, servers, attention)."""
    bots = list((await db.execute(select(Bot).order_by(Bot.created_at.desc()))).scalars().all())
    nodes = list(
        (await db.execute(select(WorkerNode).order_by(WorkerNode.is_primary.desc(), WorkerNode.created_at.asc())))
        .scalars()
        .all()
    )
    incidents = list(
        (
            await db.execute(
                select(Incident).order_by(Incident.started_at.desc()).limit(50)
            )
        )
        .scalars()
        .all()
    )

    serialized_bots: list[BotResponse] = [await serialize_bot(db, b) for b in bots]
    serialized_nodes: list[NodeResponse] = [await _serialize_node(db, n) for n in nodes]

    local_node = next((n for n in nodes if n.id == runtime.local_node_id), None)
    if local_node is not None:
        host_cpu = local_node.cpu_percent
        host_ram_pct = local_node.ram_percent
        host_ram_used = local_node.ram_used_mb
        host_ram_total = local_node.ram_total_mb
        host_disk_pct = local_node.disk_percent
    else:
        snap = runtime.telemetry.sample_host()
        host_cpu = snap["cpu_percent"]
        host_ram_pct = snap["ram_percent"]
        host_ram_used = snap["ram_used_mb"]
        host_ram_total = snap["ram_total_mb"]
        host_disk_pct = snap["disk_percent"]

    return MonitoringOverviewResponse(
        server_time=datetime.now(timezone.utc),
        bots_total=len(bots),
        bots_online=sum(1 for b in bots if b.status in {"Online", "Starting"}),
        bots_degraded=sum(1 for b in bots if b.status == "Degraded/Restarting"),
        bots_crashed=sum(1 for b in bots if b.status == "Crashed"),
        bots_stopped=sum(1 for b in bots if b.status == "Stopped"),
        nodes_total=len(nodes),
        nodes_online=sum(1 for n in nodes if n.status == "Online"),
        nodes_offline=sum(1 for n in nodes if n.status == "Offline"),
        open_incidents=sum(1 for i in incidents if i.status == "open"),
        host_cpu_percent=host_cpu,
        host_ram_percent=host_ram_pct,
        host_ram_used_mb=host_ram_used,
        host_ram_total_mb=host_ram_total,
        host_disk_percent=host_disk_pct,
        bots=serialized_bots,
        nodes=serialized_nodes,
        recent_incidents=[IncidentResponse.model_validate(i) for i in incidents],
    )


@router.get("/metrics", response_model=list[MetricSampleResponse])
async def get_metrics(
    _user: ViewerUserDep,
    db: DbDep,
    runtime: RuntimeDep,
    scope: Annotated[Literal["node", "bot"], Query()] = "node",
    target_id: Annotated[str | None, Query()] = None,
    minutes: Annotated[int, Query(ge=1, le=10080)] = 60,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> list[MetricSampleResponse]:
    """Return chronological time-series telemetry samples for a node or bot."""
    resolved_target = target_id or runtime.local_node_id
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    rows = list(
        (
            await db.execute(
                select(MetricSample)
                .where(
                    MetricSample.scope == scope,
                    MetricSample.target_id == resolved_target,
                    MetricSample.recorded_at >= cutoff,
                )
                .order_by(MetricSample.recorded_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    rows.reverse()
    return [MetricSampleResponse.model_validate(r) for r in rows]


@router.get("/incidents", response_model=list[IncidentResponse])
async def list_incidents(
    _user: ViewerUserDep,
    db: DbDep,
    status_filter: Annotated[Literal["open", "resolved", "all"], Query(alias="status")] = "all",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[IncidentResponse]:
    """List crash, node-offline, and threshold alert incidents."""
    stmt = select(Incident)
    if status_filter != "all":
        stmt = stmt.where(Incident.status == status_filter)
    stmt = stmt.order_by(Incident.started_at.desc()).limit(limit)
    rows = (await db.execute(stmt)).scalars().all()
    return [IncidentResponse.model_validate(r) for r in rows]


@router.post("/incidents/{incident_id}/resolve", response_model=IncidentResponse)
async def resolve_incident(
    incident_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
) -> IncidentResponse:
    """Manually mark an open incident as resolved."""
    inc = await db.get(Incident, incident_id)
    if inc is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found.",
            explanation=f"No incident exists with ID {incident_id!r}.",
            code="incident_not_found",
        )
    inc.status = "resolved"
    inc.resolved_at = datetime.now(timezone.utc)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="monitoring.incident_resolved",
        resource_type="incident",
        resource_id=inc.id,
        ip_address=client_ip_from_request(request),
    )
    await db.commit()
    await db.refresh(inc)
    return IncidentResponse.model_validate(inc)


@router.get("/alert-rules", response_model=list[AlertRuleResponse])
async def list_alert_rules(_user: ViewerUserDep, db: DbDep) -> list[AlertRuleResponse]:
    """List configured CPU/RAM/Disk threshold alert rules."""
    rows = (await db.execute(select(AlertRule).order_by(AlertRule.created_at.desc()))).scalars().all()
    return [AlertRuleResponse.model_validate(r) for r in rows]


@router.post("/alert-rules", response_model=AlertRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_alert_rule(
    payload: AlertRuleCreateRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
) -> AlertRuleResponse:
    """Create a threshold alert rule for nodes or bots."""
    rule = AlertRule(
        name=payload.name,
        target_type=payload.target_type,
        target_id=payload.target_id,
        metric=payload.metric,
        threshold=payload.threshold,
        duration_seconds=payload.duration_seconds,
        enabled=payload.enabled,
    )
    db.add(rule)
    await db.flush()
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="monitoring.alert_rule_created",
        resource_type="alert_rule",
        resource_id=rule.id,
        ip_address=client_ip_from_request(request),
        details=payload.model_dump(),
    )
    await db.commit()
    await db.refresh(rule)
    return AlertRuleResponse.model_validate(rule)


@router.delete("/alert-rules/{rule_id}")
async def delete_alert_rule(
    rule_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
) -> dict[str, str]:
    """Delete an alert rule."""
    rule = await db.get(AlertRule, rule_id)
    if rule is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Alert rule not found.",
            explanation=f"No alert rule exists with ID {rule_id!r}.",
            code="alert_rule_not_found",
        )
    await db.delete(rule)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="monitoring.alert_rule_deleted",
        resource_type="alert_rule",
        resource_id=rule_id,
        ip_address=client_ip_from_request(request),
    )
    await db.commit()
    return {"status": "deleted", "rule_id": rule_id}


@router.get("/uptime/{target_type}/{target_id}", response_model=UptimeSummary)
async def get_uptime(
    target_type: Literal["bot", "node"],
    target_id: str,
    _user: ViewerUserDep,
    db: DbDep,
) -> UptimeSummary:
    """Return 24h, 7d, and 30d uptime percentages for a bot or worker node."""
    return await calculate_uptime_summary(db, target_type, target_id)


@router.get("/stream", response_class=EventSourceResponse)
async def stream_monitoring_sse(
    request: Request,
    _user: ViewerUserDep,
    runtime: RuntimeDep,
) -> AsyncIterable[ServerSentEvent]:
    """Real-time SSE stream of bot/node status transitions and host metrics."""
    merged: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=300)

    async def _pump(channel: str) -> None:
        async with runtime.event_bus.subscribe(channel) as q:
            while True:
                item = await q.get()
                if merged.full():
                    try:
                        merged.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                await merged.put(item)

    t1 = asyncio.create_task(_pump("global:status"))
    t2 = asyncio.create_task(_pump("global:metrics"))
    try:
        while True:
            if await request.is_disconnected():
                break
            try:
                ev = await asyncio.wait_for(merged.get(), timeout=15.0)
                yield ServerSentEvent(event=ev.get("event", "update"), data=ev)
            except asyncio.TimeoutError:
                yield ServerSentEvent(comment="keepalive")
    finally:
        t1.cancel()
        t2.cancel()


@ws_router.websocket("/ws/events")
async def websocket_global_events(websocket: WebSocket) -> None:
    """Real-time WebSocket stream delivering bot status transitions, incidents, and telemetry."""
    runtime = websocket.app.state.runtime
    claims = await authenticate_websocket(websocket, runtime)
    if claims is None:
        await websocket.close(code=4401)
        return

    await websocket.accept()
    merged: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=300)

    async def _pump(channel: str) -> None:
        async with runtime.event_bus.subscribe(channel) as q:
            while True:
                item = await q.get()
                if merged.full():
                    try:
                        merged.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                await merged.put(item)

    t1 = asyncio.create_task(_pump("global:status"))
    t2 = asyncio.create_task(_pump("global:metrics"))
    try:
        while True:
            try:
                ev = await asyncio.wait_for(merged.get(), timeout=15.0)
                await websocket.send_json(ev)
            except asyncio.TimeoutError:
                await websocket.send_json({"event": "ping", "data": {}})
    except WebSocketDisconnect:
        pass
    except Exception:
        with contextlib.suppress(Exception):
            await websocket.close()
    finally:
        t1.cancel()
        t2.cancel()
