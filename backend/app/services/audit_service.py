"""Database-backed tamper-evident SHA-256 hash-chained audit logging helper."""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AuditLog
from ..security import GENESIS_HASH, AuditChain, AuditEvent, AuditVerificationResult

_AUDIT_LOCK = asyncio.Lock()


async def append_audit_log(
    session: AsyncSession,
    *,
    actor_id: str | None,
    actor_username: str,
    actor_role: str,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "success",
    ip_address: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """Append a hash-chained immutable audit entry to the database."""
    async with _AUDIT_LOCK:
        latest_res = await session.execute(
            select(AuditLog).order_by(AuditLog.seq.desc()).limit(1)
        )
        latest = latest_res.scalar_one_or_none()
        prev_hash = latest.entry_hash if latest is not None else GENESIS_HASH
        next_seq = (latest.seq + 1) if latest is not None else 1

        event = AuditChain.create_entry(
            prev_hash=prev_hash,
            seq=next_seq,
            actor=actor_username,
            actor_role=actor_role,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            ip_address=ip_address,
            metadata=details or {},
        )

        row = AuditLog(
            seq=event.seq,
            actor_id=actor_id,
            actor_username=event.actor,
            actor_role=event.actor_role or actor_role,
            action=event.action,
            resource_type=event.resource_type,
            resource_id=event.resource_id,
            outcome=event.outcome,
            ip_address=event.ip_address,
            details=event.metadata,
            timestamp_iso=event.timestamp,
            prev_hash=event.prev_hash,
            entry_hash=event.event_hash,
        )
        session.add(row)
        await session.flush()
        return row


async def verify_audit_chain_db(session: AsyncSession) -> AuditVerificationResult:
    """Verify hash-chain integrity across all persisted audit entries."""
    res = await session.execute(select(AuditLog).order_by(AuditLog.seq.asc()))
    rows = list(res.scalars().all())
    events = [
        AuditEvent(
            seq=r.seq,
            timestamp=r.timestamp_iso,
            actor=r.actor_username,
            actor_role=r.actor_role,
            action=r.action,
            resource_type=r.resource_type,
            resource_id=r.resource_id,
            outcome=r.outcome,
            ip_address=r.ip_address,
            metadata=r.details or {},
            prev_hash=r.prev_hash,
            event_hash=r.entry_hash,
        )
        for r in rows
    ]
    return AuditChain.verify_chain(events, genesis_hash=GENESIS_HASH)
