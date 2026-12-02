"""Outgoing webhook alert dispatcher (Discord, Telegram, Slack, generic HTTP) with SSRF guard."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import WebhookTarget
from ..security import SSRFError, SecretVault, validate_webhook_url

logger = logging.getLogger(__name__)


def mask_webhook_url(url: str) -> str:
    """Return scheme + host with masked path/token for safe UI display."""
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    path_parts = [p for p in parsed.path.split("/") if p]
    if not path_parts:
        return f"{parsed.scheme}://{parsed.netloc}/"
    return f"{parsed.scheme}://{parsed.netloc}/{path_parts[0]}/••••"


def _format_provider_payload(
    provider: str,
    event_name: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    title = payload.get("title") or f"IPYNB Host Event: {event_name}"
    detail = payload.get("detail") or json.dumps(payload, default=str)
    text = f"[{event_name}] {title}\n{detail}"

    if provider == "discord":
        return {"content": text[:1900], "username": "IPYNB Host Monitor"}
    if provider == "slack":
        return {"text": text[:3000]}
    if provider == "telegram":
        # Compatible with Telegram Bot API sendMessage webhook or relay URL
        return {"text": text[:4000], "disable_web_page_preview": True}
    return {
        "event": event_name,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": payload,
    }


class WebhookDispatcher:
    """Decrypts, SSRF-validates, signs, and delivers webhook notifications."""

    def __init__(
        self,
        vault: SecretVault,
        *,
        allow_http: bool = False,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._vault = vault
        self._allow_http = allow_http
        self._timeout_seconds = timeout_seconds

    def update_vault(self, vault: SecretVault) -> None:
        self._vault = vault

    async def deliver_single(
        self,
        target: WebhookTarget,
        event_name: str,
        payload: dict[str, Any],
    ) -> tuple[int | None, str | None]:
        """Deliver one webhook notification safely, validating URL against SSRF first."""
        try:
            url = self._vault.decrypt(f"webhook_{target.id}", "WEBHOOK_URL", target.url_encrypted)
        except Exception as exc:
            return None, f"Failed to decrypt webhook URL: {exc}"

        try:
            validated = validate_webhook_url(url, allow_http=self._allow_http)
        except SSRFError as exc:
            return None, f"SSRF check blocked webhook delivery: {exc}"

        body_dict = _format_provider_payload(target.provider, event_name, payload)
        body_bytes = json.dumps(body_dict, default=str).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-IPYNB-Event": event_name}

        if target.secret_encrypted:
            try:
                signing_secret = self._vault.decrypt(
                    f"webhook_{target.id}", "WEBHOOK_SECRET", target.secret_encrypted
                )
                sig = hmac.new(
                    signing_secret.encode("utf-8"), body_bytes, hashlib.sha256
                ).hexdigest()
                headers["X-IPYNB-Signature-256"] = f"sha256={sig}"
            except Exception as exc:
                logger.warning("Failed to sign webhook %s: %s", target.id, exc)

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds, follow_redirects=False
            ) as client:
                resp = await client.post(validated.url, content=body_bytes, headers=headers)
                if resp.status_code >= 400:
                    return resp.status_code, f"Webhook endpoint returned HTTP {resp.status_code}"
                return resp.status_code, None
        except Exception as exc:
            return None, str(exc)

    async def dispatch(
        self,
        session: AsyncSession,
        event_name: str,
        payload: dict[str, Any],
    ) -> int:
        """Dispatch an event to all matching enabled webhook targets."""
        res = await session.execute(
            select(WebhookTarget).where(WebhookTarget.enabled.is_(True))
        )
        targets = list(res.scalars().all())
        delivered = 0
        now = datetime.now(timezone.utc)

        for target in targets:
            events = target.events or []
            if events and "*" not in events and event_name not in events:
                continue
            status_code, err = await self.deliver_single(target, event_name, payload)
            target.last_status_code = status_code
            target.last_error = err
            target.last_triggered_at = now
            if err is None:
                delivered += 1
        return delivered
