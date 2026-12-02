"""Immutable hash-chained audit trail viewer, integrity verifier, and AES-256-GCM key rotation."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, status
from sqlalchemy import select

from ..deps import AdminUserDep, DbDep, RuntimeDep, ViewerUserDep, client_ip_from_request
from ..models import AuditLog, BotEnvVar, User, WebhookTarget
from ..schemas import (
    AuditLogResponse,
    AuditVerifyResponse,
    MasterKeyRotateRequest,
    MasterKeyRotateResponse,
)
from ..security import SecretVault
from ..services.audit_service import append_audit_log, verify_audit_chain_db
from ..services.errors import ApiError

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("/logs", response_model=list[AuditLogResponse])
async def list_audit_logs(
    _user: ViewerUserDep,
    db: DbDep,
    action: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditLogResponse]:
    """List immutable hash-chained audit events (newest first)."""
    stmt = select(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    stmt = stmt.order_by(AuditLog.seq.desc()).offset(offset).limit(limit)
    rows = (await db.execute(stmt)).scalars().all()
    return [AuditLogResponse.model_validate(r) for r in rows]


@router.get("/verify", response_model=AuditVerifyResponse)
async def verify_audit_logs(_user: ViewerUserDep, db: DbDep) -> AuditVerifyResponse:
    """Verify SHA-256 prev_hash/entry_hash linkage across the entire audit trail."""
    res = await verify_audit_chain_db(db)
    return AuditVerifyResponse(
        valid=res.valid,
        total_entries=res.checked_count,
        broken_at_seq=res.broken_seq,
        message=res.reason or f"Verified {res.checked_count} audit entries cleanly.",
    )


@router.post("/rotate-master-key", response_model=MasterKeyRotateResponse)
async def rotate_master_key(
    payload: MasterKeyRotateRequest,
    request: Request,
    admin: AdminUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> MasterKeyRotateResponse:
    """Rotate the AES-256-GCM vault master key across all encrypted env vars, TOTP seeds, and webhooks."""
    if payload.confirm_phrase.strip().upper() != "ROTATE":
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Confirmation phrase mismatch; expected 'ROTATE'.",
            explanation="Type ROTATE to confirm master key rotation across all vaulted secrets.",
            code="confirm_phrase_mismatch",
        )

    old_vault = runtime.vault
    new_vault = SecretVault(payload.new_master_key)

    env_rows = list((await db.execute(select(BotEnvVar))).scalars().all())
    max_key_ver = 1
    for ev in env_rows:
        ev.encrypted_value = old_vault.rotate_token(ev.bot_id, ev.key, ev.encrypted_value, new_vault)
        ev.key_version += 1
        max_key_ver = max(max_key_ver, ev.key_version)

    user_rows = list(
        (await db.execute(select(User).where(User.totp_secret_encrypted.is_not(None))))
        .scalars()
        .all()
    )
    rotated_totp = 0
    for u in user_rows:
        if u.totp_secret_encrypted:
            u.totp_secret_encrypted = old_vault.rotate_token(
                f"user_{u.id}", "TOTP_SECRET", u.totp_secret_encrypted, new_vault
            )
            rotated_totp += 1

    wh_rows = list((await db.execute(select(WebhookTarget))).scalars().all())
    for wh in wh_rows:
        wh.url_encrypted = old_vault.rotate_token(
            f"webhook_{wh.id}", "WEBHOOK_URL", wh.url_encrypted, new_vault
        )
        if wh.secret_encrypted:
            wh.secret_encrypted = old_vault.rotate_token(
                f"webhook_{wh.id}", "WEBHOOK_SECRET", wh.secret_encrypted, new_vault
            )

    await append_audit_log(
        db,
        actor_id=admin.id,
        actor_username=admin.username,
        actor_role=admin.role,
        action="security.master_key_rotated",
        resource_type="vault",
        resource_id=None,
        ip_address=client_ip_from_request(request),
        details={
            "rotated_env_vars": len(env_rows),
            "rotated_totp_secrets": rotated_totp,
            "rotated_webhooks": len(wh_rows),
            "new_key_version": max_key_ver,
        },
    )
    await db.commit()

    # Swap runtime vaults atomically after DB commit succeeds
    runtime.vault = new_vault
    runtime.supervisor.update_vault(new_vault)
    runtime.webhook_dispatcher.update_vault(new_vault)

    return MasterKeyRotateResponse(
        rotated_env_vars=len(env_rows),
        rotated_totp_secrets=rotated_totp,
        rotated_webhooks=len(wh_rows),
        new_key_version=max_key_ver,
    )
