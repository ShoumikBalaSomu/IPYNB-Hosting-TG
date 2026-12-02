"""SSRF-guarded outgoing webhook targets (Discord, Telegram, Slack, generic HTTP)."""

from __future__ import annotations

from fastapi import APIRouter, Request, status
from sqlalchemy import select

from ..deps import DbDep, OperatorUserDep, RuntimeDep, ViewerUserDep, client_ip_from_request
from ..models import WebhookTarget, new_uuid
from ..schemas import WebhookCreateRequest, WebhookResponse
from ..security import SSRFError, validate_webhook_url
from ..services.audit_service import append_audit_log
from ..services.errors import ApiError, explain_error_text
from ..services.webhooks import mask_webhook_url

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


@router.get("", response_model=list[WebhookResponse])
async def list_webhooks(_user: ViewerUserDep, db: DbDep) -> list[WebhookResponse]:
    """List configured webhook alert targets (URLs masked)."""
    rows = (
        await db.execute(select(WebhookTarget).order_by(WebhookTarget.created_at.desc()))
    ).scalars().all()
    return [WebhookResponse.model_validate(r) for r in rows]


@router.post("", response_model=WebhookResponse, status_code=status.HTTP_201_CREATED)
async def create_webhook(
    payload: WebhookCreateRequest,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> WebhookResponse:
    """Validate an outgoing webhook URL against SSRF, encrypt it, and store it."""
    try:
        validated = validate_webhook_url(
            payload.url, allow_http=runtime.settings.webhook_allow_http
        )
    except SSRFError as exc:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            explanation=explain_error_text(str(exc)),
            code="ssrf_blocked",
        ) from exc

    wid = new_uuid()
    url_encrypted = runtime.vault.encrypt(f"webhook_{wid}", "WEBHOOK_URL", validated.url)
    secret_encrypted = (
        runtime.vault.encrypt(f"webhook_{wid}", "WEBHOOK_SECRET", payload.secret)
        if payload.secret
        else None
    )

    row = WebhookTarget(
        id=wid,
        name=payload.name,
        provider=payload.provider,
        url_encrypted=url_encrypted,
        url_masked=mask_webhook_url(validated.url),
        secret_encrypted=secret_encrypted,
        events=payload.events,
        enabled=payload.enabled,
    )
    db.add(row)
    await db.flush()
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="webhook.created",
        resource_type="webhook",
        resource_id=row.id,
        ip_address=client_ip_from_request(request),
        details={"name": row.name, "provider": row.provider},
    )
    await db.commit()
    await db.refresh(row)
    return WebhookResponse.model_validate(row)


@router.post("/{webhook_id}/test")
async def test_webhook(
    webhook_id: str,
    user: OperatorUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> dict[str, object]:
    """Send a test notification to a configured webhook target."""
    target = await db.get(WebhookTarget, webhook_id)
    if target is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Webhook target not found.",
            explanation=f"No webhook exists with ID {webhook_id!r}.",
            code="webhook_not_found",
        )
    status_code, err = await runtime.webhook_dispatcher.deliver_single(
        target,
        "webhook.test",
        {
            "title": f"Test alert from IPYNB Hosting Server",
            "detail": f"Triggered manually by {user.username}.",
        },
    )
    target.last_status_code = status_code
    target.last_error = err
    await db.commit()
    return {"ok": err is None, "status_code": status_code, "error": err}


@router.delete("/{webhook_id}")
async def delete_webhook(
    webhook_id: str,
    request: Request,
    user: OperatorUserDep,
    db: DbDep,
) -> dict[str, str]:
    """Delete a webhook alert target."""
    target = await db.get(WebhookTarget, webhook_id)
    if target is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Webhook target not found.",
            explanation=f"No webhook exists with ID {webhook_id!r}.",
            code="webhook_not_found",
        )
    await db.delete(target)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="webhook.deleted",
        resource_type="webhook",
        resource_id=webhook_id,
        ip_address=client_ip_from_request(request),
        details={"name": target.name},
    )
    await db.commit()
    return {"status": "deleted", "webhook_id": webhook_id}
