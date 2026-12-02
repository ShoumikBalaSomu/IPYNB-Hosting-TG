"""Federated worker node registration, heartbeats, job polling, draining, and failover."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, status
from sqlalchemy import select

from ..deps import (
    AdminUserDep,
    DbDep,
    FederationAuthDep,
    OperatorUserDep,
    RuntimeDep,
    ViewerUserDep,
    client_ip_from_request,
)
from ..models import Bot, BotEnvVar, BotLog, MetricSample, NodeJob, NotebookVersion, WorkerNode
from ..schemas import (
    NodeHeartbeatRequest,
    NodeJobResponse,
    NodeJobResultRequest,
    NodeRegisterRequest,
    NodeResponse,
)
from ..security import resolve_jailed_path
from ..services.audit_service import append_audit_log
from ..services.errors import ApiError, explain_error_text
from ..services.uptime import (
    calculate_uptime_summary,
    check_stale_nodes_and_failover,
    open_incident,
    record_uptime_check,
    resolve_open_incidents,
    select_healthy_node,
)

router = APIRouter(prefix="/api/nodes", tags=["nodes"])


@router.get("", response_model=list[NodeResponse])
async def list_nodes(_user: ViewerUserDep, db: DbDep) -> list[NodeResponse]:
    """List local and federated worker nodes with live metrics and uptime percentages."""
    rows = (
        await db.execute(
            select(WorkerNode).order_by(WorkerNode.is_primary.desc(), WorkerNode.created_at.asc())
        )
    ).scalars().all()
    result: list[NodeResponse] = []
    for node in rows:
        out = NodeResponse.model_validate(node)
        out.uptime = await calculate_uptime_summary(db, "node", node.id)
        result.append(out)
    return result


@router.post("/register", response_model=NodeResponse, status_code=status.HTTP_201_CREATED)
async def register_node(
    payload: NodeRegisterRequest,
    _auth: FederationAuthDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> NodeResponse:
    """Register or re-activate a federated worker node using X-Federation-Token or admin auth."""
    now = datetime.now(timezone.utc)
    node = (
        await db.execute(select(WorkerNode).where(WorkerNode.name == payload.name))
    ).scalar_one_or_none()
    if node is None:
        node = WorkerNode(
            name=payload.name,
            node_type="federated",
            region=payload.region,
            provider=payload.provider,
            base_url=payload.base_url,
            status="Online",
            is_primary=payload.is_primary,
            max_bots=payload.max_bots,
            capabilities=payload.capabilities,
            last_heartbeat_at=now,
        )
        db.add(node)
    else:
        node.region = payload.region
        node.provider = payload.provider
        node.base_url = payload.base_url
        node.max_bots = payload.max_bots
        node.is_primary = payload.is_primary
        node.capabilities = payload.capabilities
        node.status = "Online"
        node.last_heartbeat_at = now

    await db.flush()
    await resolve_open_incidents(db, "node", node.id)
    await record_uptime_check(db, "node", node.id, "Online", True, latency_ms=2.0)
    await db.commit()
    await db.refresh(node)

    await runtime.event_bus.publish(
        "global:status",
        "node.registered",
        {"node_id": node.id, "name": node.name, "provider": node.provider, "region": node.region},
    )
    out = NodeResponse.model_validate(node)
    out.uptime = await calculate_uptime_summary(db, "node", node.id)
    return out


@router.post("/{node_id}/heartbeat", response_model=NodeResponse)
async def node_heartbeat(
    node_id: str,
    payload: NodeHeartbeatRequest,
    _auth: FederationAuthDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> NodeResponse:
    """Ingest periodic psutil metrics & heartbeats from a federated worker node."""
    node = await db.get(WorkerNode, node_id)
    if node is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Worker node not found.",
            explanation=f"No worker node registered with ID {node_id!r}.",
            code="node_not_found",
        )

    now = datetime.now(timezone.utc)
    node.status = "Online"
    node.cpu_percent = payload.cpu_percent
    node.ram_percent = payload.ram_percent
    node.ram_used_mb = payload.ram_used_mb
    node.ram_total_mb = payload.ram_total_mb
    node.disk_percent = payload.disk_percent
    node.disk_read_bytes = payload.disk_read_bytes
    node.disk_write_bytes = payload.disk_write_bytes
    node.net_sent_bytes = payload.net_sent_bytes
    node.net_recv_bytes = payload.net_recv_bytes
    node.active_bots = payload.active_bots
    node.last_heartbeat_at = now

    db.add(
        MetricSample(
            scope="node",
            target_id=node.id,
            cpu_percent=payload.cpu_percent,
            ram_percent=payload.ram_percent,
            ram_mb=payload.ram_used_mb,
            recorded_at=now,
        )
    )
    await resolve_open_incidents(db, "node", node.id)
    await record_uptime_check(db, "node", node.id, "Online", True, latency_ms=2.0)

    total_ram = max(payload.ram_total_mb, 1.0)
    for report in payload.bot_reports:
        bot_id = report.get("bot_id")
        if not bot_id:
            continue
        bot = await db.get(Bot, str(bot_id))
        if bot is not None and bot.assigned_node_id == node.id:
            bot.cpu_percent = float(report.get("cpu_percent") or 0.0)
            bot.ram_mb = float(report.get("ram_mb") or 0.0)
            if report.get("pid"):
                bot.pid = int(report["pid"])
            bot.last_heartbeat_at = now
            db.add(
                MetricSample(
                    scope="bot",
                    target_id=bot.id,
                    cpu_percent=bot.cpu_percent,
                    ram_percent=round(min(100.0, (bot.ram_mb / total_ram) * 100.0), 2),
                    ram_mb=bot.ram_mb,
                    recorded_at=now,
                )
            )

    await runtime.telemetry.evaluate_alert_rules(
        db, now=now, webhook_dispatcher=runtime.webhook_dispatcher
    )
    await db.commit()
    await db.refresh(node)

    await runtime.event_bus.publish(
        "global:metrics",
        "node.heartbeat",
        {
            "node_id": node.id,
            "name": node.name,
            "cpu_percent": node.cpu_percent,
            "ram_percent": node.ram_percent,
            "active_bots": node.active_bots,
        },
    )
    out = NodeResponse.model_validate(node)
    out.uptime = await calculate_uptime_summary(db, "node", node.id)
    return out


@router.get("/{node_id}/jobs", response_model=list[NodeJobResponse])
async def poll_node_jobs(
    node_id: str,
    _auth: FederationAuthDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> list[NodeJobResponse]:
    """Return pending jobs for a federated node, decrypting env vars in-memory only on dispatch."""
    node = await db.get(WorkerNode, node_id)
    if node is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Worker node not found.",
            explanation=f"No worker node registered with ID {node_id!r}.",
            code="node_not_found",
        )

    rows = list(
        (
            await db.execute(
                select(NodeJob)
                .where(NodeJob.node_id == node_id, NodeJob.status == "pending")
                .order_by(NodeJob.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    responses: list[NodeJobResponse] = []
    for job in rows:
        dynamic_payload: dict[str, Any] = dict(job.payload or {})
        if job.action in {"start", "restart", "run_cells"}:
            bot = await db.get(Bot, job.bot_id)
            if bot is not None and job.version_id:
                ver = await db.get(NotebookVersion, job.version_id)
                if ver is not None:
                    dynamic_payload["notebook_json"] = ver.raw_ipynb_json
                dynamic_payload["ram_limit_mb"] = bot.ram_limit_mb
                try:
                    bot_ws = resolve_jailed_path(runtime.settings.workspaces_dir, bot.id)
                    req_path = bot_ws / "requirements.txt"
                    if req_path.is_file():
                        dynamic_payload["requirements_text"] = req_path.read_text(encoding="utf-8")
                except Exception as exc:
                    logging.getLogger(__name__).debug("Optional requirements read skipped: %s", exc)

                env_rows = (
                    await db.execute(select(BotEnvVar).where(BotEnvVar.bot_id == bot.id))
                ).scalars().all()
                env_map: dict[str, str] = {
                    "BOT_ID": bot.name,
                    "BOT_ACCESS_MODE": bot.access_mode or "everyone",
                    "BOT_ALLOWED_USERS": ",".join(bot.allowed_users or []),
                    "BOT_BLOCKED_USERS": ",".join(bot.blocked_users or []),
                    "BOT_ACCESS_DENIED_MESSAGE": (
                        bot.access_denied_message or "You do not have permission to use this bot."
                    ),
                }
                for ev in env_rows:
                    env_map[ev.key] = runtime.vault.decrypt(bot.id, ev.key, ev.encrypted_value)
                dynamic_payload["env_vars"] = env_map

        job.status = "dispatched"
        responses.append(
            NodeJobResponse(
                id=job.id,
                bot_id=job.bot_id,
                node_id=job.node_id,
                version_id=job.version_id,
                action=job.action,
                start_cell=job.start_cell,
                end_cell=job.end_cell,
                status="dispatched",
                payload=dynamic_payload,
                created_at=job.created_at,
            )
        )

    await db.commit()
    return responses


@router.post("/{node_id}/jobs/{job_id}/report")
async def report_node_job(
    node_id: str,
    job_id: str,
    payload: NodeJobResultRequest,
    _auth: FederationAuthDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> dict[str, str]:
    """Accept live log lines and execution status updates from a federated worker node."""
    job = await db.get(NodeJob, job_id)
    if job is None or job.node_id != node_id:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Node job not found.",
            explanation=f"No job {job_id!r} exists for node {node_id!r}.",
            code="job_not_found",
        )

    job.status = payload.status
    bot = await db.get(Bot, job.bot_id)
    now = datetime.now(timezone.utc)

    if bot is not None:
        if payload.bot_status:
            bot.status = payload.bot_status
        if payload.pid is not None:
            bot.pid = payload.pid
        if payload.exit_code is not None:
            bot.last_exit_code = payload.exit_code
        if payload.cpu_percent is not None:
            bot.cpu_percent = payload.cpu_percent
        if payload.ram_mb is not None:
            bot.ram_mb = payload.ram_mb

        if payload.bot_status == "Online":
            bot.last_started_at = bot.last_started_at or now
            bot.last_heartbeat_at = now
            await resolve_open_incidents(db, "bot", bot.id)
        elif payload.bot_status == "Crashed":
            bot.pid = None
            bot.desired_state = "stopped"
            bot.last_error = payload.error or f"Process exited with code {payload.exit_code}"
            bot.last_error_explanation = explain_error_text(
                bot.last_error, exit_code=payload.exit_code
            )
            await open_incident(
                session=db,
                target_type="bot",
                target_id=bot.id,
                target_name=bot.name,
                severity="critical",
                title=f"Bot '{bot.name}' crashed on worker node",
                detail=bot.last_error,
                explanation=bot.last_error_explanation,
                exit_code=payload.exit_code,
            )
            await runtime.webhook_dispatcher.dispatch(
                db,
                "bot.crashed",
                {
                    "title": f"Bot '{bot.name}' crashed",
                    "detail": bot.last_error_explanation,
                    "bot_id": bot.id,
                    "exit_code": payload.exit_code,
                },
            )
        elif payload.bot_status == "Stopped":
            bot.pid = None
            bot.desired_state = "stopped"
            bot.last_stopped_at = now

        for item in payload.logs:
            row = BotLog(
                bot_id=bot.id,
                run_id=job.id,
                stream=str(item.get("stream", "stdout")),
                level=str(item.get("level", "INFO")),
                message=str(item.get("message", "")),
                created_at=now,
            )
            db.add(row)
            await db.flush()
            await runtime.event_bus.publish(
                f"bot_logs:{bot.id}",
                "log.line",
                {
                    "id": row.id,
                    "bot_id": bot.id,
                    "run_id": job.id,
                    "stream": row.stream,
                    "level": row.level,
                    "message": row.message,
                    "created_at": row.created_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                },
            )

        await runtime.event_bus.publish(
            "global:status",
            "bot.status",
            {
                "bot_id": bot.id,
                "name": bot.name,
                "status": bot.status,
                "assigned_node_id": bot.assigned_node_id,
            },
        )

    await db.commit()
    return {"status": "ok"}


@router.post("/reconcile")
async def reconcile_failover(
    _auth: FederationAuthDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> dict[str, Any]:
    """Check for stale/offline federated nodes and trigger failover reassignment immediately."""
    failovers = await check_stale_nodes_and_failover(
        db,
        local_node_id=runtime.local_node_id,
        heartbeat_timeout_seconds=runtime.settings.node_heartbeat_timeout_seconds,
        event_bus=runtime.event_bus,
        webhook_dispatcher=runtime.webhook_dispatcher,
        local_supervisor=runtime.supervisor,
    )
    return {"failovers": failovers, "count": len(failovers)}


@router.post("/{node_id}/drain")
async def drain_node(
    node_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> dict[str, Any]:
    """Drain a worker node and reassign its running bots to healthy nodes."""
    node = await db.get(WorkerNode, node_id)
    if node is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Worker node not found.",
            explanation=f"No worker node exists with ID {node_id!r}.",
            code="node_not_found",
        )
    node.status = "Draining"
    reassigned: list[dict[str, str]] = []
    bots = list(
        (
            await db.execute(
                select(Bot).where(Bot.assigned_node_id == node.id, Bot.desired_state == "running")
            )
        )
        .scalars()
        .all()
    )
    for bot in bots:
        target = await select_healthy_node(db, exclude_node_id=node.id)
        if target is None:
            continue
        bot.assigned_node_id = target.id
        bot.status = "Degraded/Restarting"
        if target.id == runtime.local_node_id:
            await runtime.supervisor.schedule_start(bot.id)
        else:
            db.add(
                NodeJob(
                    bot_id=bot.id,
                    node_id=target.id,
                    version_id=bot.active_version_id,
                    action="start",
                    start_cell=bot.start_cell,
                    end_cell=bot.end_cell,
                    status="pending",
                    payload={"reason": "drain"},
                )
            )
        reassigned.append({"bot_id": bot.id, "to_node_id": target.id})

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="node.drained",
        resource_type="node",
        resource_id=node.id,
        ip_address=client_ip_from_request(request),
        details={"reassigned": reassigned},
    )
    await db.commit()
    return {"status": "draining", "reassigned": reassigned}


@router.delete("/{node_id}")
async def delete_node(
    node_id: str,
    request: Request,
    admin: AdminUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> dict[str, str]:
    """Delete a federated standby worker node (admin only; local host node cannot be removed)."""
    if node_id == runtime.local_node_id:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete the primary local host node.",
            explanation="The local control-plane node is always active and cannot be deleted.",
            code="cannot_delete_local_node",
        )
    node = await db.get(WorkerNode, node_id)
    if node is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Worker node not found.",
            explanation=f"No worker node exists with ID {node_id!r}.",
            code="node_not_found",
        )
    await db.delete(node)
    await append_audit_log(
        db,
        actor_id=admin.id,
        actor_username=admin.username,
        actor_role=admin.role,
        action="node.deleted",
        resource_type="node",
        resource_id=node_id,
        ip_address=client_ip_from_request(request),
        details={"name": node.name},
    )
    await db.commit()
    return {"status": "deleted", "node_id": node_id}
