"""Shared runtime container, FastAPI dependencies, RBAC guards, and WebSocket auth helpers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Header, HTTPException, Request, WebSocket, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import Settings
from .db import get_db, get_session_factory
from .models import RevokedToken, User
from .security import (
    CSRFProtector,
    InMemorySlidingWindowRateLimiter,
    InMemoryTokenBlocklist,
    JWTManager,
    Role,
    SecretVault,
    TokenClaims,
    TokenError,
    extract_client_ip,
    extract_token_from_request,
)
from .services.errors import ApiError
from .services.events import EventBus
from .services.scheduler import BotSchedulerService
from .services.supervisor import BotSupervisor
from .services.telemetry import TelemetryService
from .services.webhooks import WebhookDispatcher


@dataclass
class AppRuntime:
    """Process-scoped runtime dependencies attached to `app.state.runtime`."""

    settings: Settings
    vault: SecretVault
    token_blocklist: InMemoryTokenBlocklist
    jwt_manager: JWTManager
    csrf_protector: CSRFProtector
    rate_limiter: InMemorySlidingWindowRateLimiter
    event_bus: EventBus
    telemetry: TelemetryService
    webhook_dispatcher: WebhookDispatcher
    supervisor: BotSupervisor
    scheduler: BotSchedulerService
    local_node_id: str
    monitor_task: asyncio.Task[None] | None = None


def get_runtime(request: Request) -> AppRuntime:
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise RuntimeError("Application runtime is not initialized.")
    return runtime


RuntimeDep = Annotated[AppRuntime, Depends(get_runtime)]
DbDep = Annotated[AsyncSession, Depends(get_db)]


async def is_jti_revoked_db(jti: str) -> bool:
    """Async JWT revocation check backed by the `revoked_tokens` table."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        existing = await session.get(RevokedToken, jti)
        return existing is not None


async def get_current_claims(
    request: Request,
    runtime: RuntimeDep,
) -> TokenClaims:
    """Extract and verify JWT access claims from Bearer header or HttpOnly cookie."""
    claims = await runtime.jwt_manager.get_current_claims(request)
    return claims


async def get_current_user(
    claims: Annotated[TokenClaims, Depends(get_current_claims)],
    db: DbDep,
) -> User:
    """Resolve authenticated active User row matching JWT claims."""
    user = await db.get(User, claims.sub)
    if user is None or not user.is_active:
        raise ApiError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is missing or disabled.",
            explanation="Your user account could not be found or has been deactivated.",
            code="user_inactive",
        )
    return user


CurrentClaimsDep = Annotated[TokenClaims, Depends(get_current_claims)]
CurrentUserDep = Annotated[User, Depends(get_current_user)]


def require_min_role(min_role: Role):
    """Build a FastAPI dependency enforcing minimum hierarchical RBAC role."""

    async def _guard(
        request: Request,
        runtime: RuntimeDep,
        db: DbDep,
    ) -> User:
        checker = runtime.jwt_manager.require_min_role(min_role)
        claims = await checker(request)
        user = await db.get(User, claims.sub)
        if user is None or not user.is_active:
            raise ApiError(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Account is missing or disabled.",
                explanation="Your session refers to an inactive or deleted user.",
                code="user_inactive",
            )
        # Re-check DB role in case admin downgraded the user while token was active
        from .security import has_minimum_role

        if not has_minimum_role(user.role, min_role):
            raise ApiError(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{user.role}' is insufficient; requires at least '{min_role.value}'.",
                explanation=(
                    f"Your account role ({user.role}) does not have permission for this action. "
                    f"Ask an administrator for at least '{min_role.value}' privileges."
                ),
                code="forbidden",
            )
        return user

    return _guard


ViewerUserDep = Annotated[User, Depends(require_min_role(Role.VIEWER))]
OperatorUserDep = Annotated[User, Depends(require_min_role(Role.OPERATOR))]
AdminUserDep = Annotated[User, Depends(require_min_role(Role.ADMIN))]


async def require_federation_or_admin(
    request: Request,
    runtime: RuntimeDep,
    db: DbDep,
    x_federation_token: Annotated[str | None, Header(alias="X-Federation-Token")] = None,
    x_node_token: Annotated[str | None, Header(alias="X-Node-Token")] = None,
) -> str:
    """Authenticate worker node machine calls via constant-time token OR admin session."""
    import hmac

    token_candidate = x_federation_token or x_node_token
    if token_candidate:
        if hmac.compare_digest(token_candidate.strip(), runtime.settings.federation_token):
            return "federation-node"
        raise ApiError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid federation token.",
            explanation="The X-Federation-Token header did not match the control plane secret.",
            code="invalid_federation_token",
        )

    raw_jwt, _src = extract_token_from_request(request)
    if raw_jwt:
        claims = await runtime.jwt_manager.verify_token_async(raw_jwt, expected_type="access")
        user = await db.get(User, claims.sub)
        if user is not None and user.is_active and user.role == Role.ADMIN.value:
            return f"admin:{user.username}"

    raise ApiError(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Federation credentials required.",
        explanation="Provide a valid X-Federation-Token header or authenticate as an admin.",
        code="federation_auth_required",
    )


FederationAuthDep = Annotated[str, Depends(require_federation_or_admin)]


def is_allowed_ws_origin(
    origin: str | None,
    allowed_origins: list[str],
    *,
    same_origin: str | None = None,
) -> bool:
    """Allow non-browser clients, explicit allowlisted origins, or strictly same-origin requests."""
    if not origin:
        return True
    normalized = origin.strip().rstrip("/").lower()
    if same_origin and normalized == same_origin.strip().rstrip("/").lower():
        return True
    allowed = {o.strip().rstrip("/").lower() for o in allowed_origins if o.strip()}
    return normalized in allowed


def _resolve_ws_same_origin(websocket: WebSocket, *, trust_proxy: bool) -> str | None:
    raw_host = (
        websocket.headers.get("x-forwarded-host") if trust_proxy else None
    ) or websocket.headers.get("host")
    if not raw_host:
        return None
    host = raw_host.split(",", 1)[0].strip().lower()
    if not host or any(ch.isspace() for ch in host):
        return None

    raw_proto = (
        websocket.headers.get("x-forwarded-proto") if trust_proxy else None
    ) or websocket.url.scheme
    proto = raw_proto.split(",", 1)[0].strip().lower() if raw_proto else "http"
    http_scheme = "https" if proto in {"https", "wss"} else "http"
    parsed = urlsplit(f"{http_scheme}://{host}")
    if not parsed.netloc:
        return None
    return f"{http_scheme}://{parsed.netloc}".lower()


async def authenticate_websocket(websocket: WebSocket, runtime: RuntimeDep) -> TokenClaims | None:
    """Verify WebSocket Origin allowlist (or same-origin Host) and JWT credentials."""
    origin = websocket.headers.get("origin")
    same_origin = _resolve_ws_same_origin(websocket, trust_proxy=runtime.settings.trust_proxy)
    if not is_allowed_ws_origin(origin, runtime.settings.cors_origins, same_origin=same_origin):
        return None

    token: str | None = None
    auth_hdr = websocket.headers.get("authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        token = auth_hdr.split(" ", 1)[1].strip()
    if not token:
        token = websocket.cookies.get(runtime.jwt_manager.access_cookie_name)
    if not token:
        token = websocket.query_params.get("token")
    if not token:
        return None
    try:
        return await runtime.jwt_manager.verify_token_async(token, expected_type="access")
    except TokenError:
        return None


def client_ip_from_request(request: Request) -> str:
    runtime = getattr(request.app.state, "runtime", None)
    trust_proxy = bool(runtime.settings.trust_proxy) if runtime is not None else False
    return extract_client_ip(request, trust_proxy=trust_proxy)
