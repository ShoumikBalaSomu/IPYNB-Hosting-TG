"""Authentication, Argon2id password auth, HttpOnly JWT cookies, TOTP 2FA, and RBAC routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import func, select

from ..deps import (
    AdminUserDep,
    CurrentUserDep,
    DbDep,
    RuntimeDep,
    client_ip_from_request,
)
from ..models import RevokedToken, User
from ..schemas import (
    AuthSessionResponse,
    LoginRequest,
    RegisterRequest,
    SessionStatusResponse,
    TotpEnableResponse,
    TotpSetupResponse,
    TotpVerifyRequest,
    UserRoleUpdateRequest,
    UserSummary,
)
from ..security import (
    DEFAULT_ACCESS_COOKIE,
    DEFAULT_REFRESH_COOKIE,
    Role,
    TokenError,
    clear_auth_cookies,
    extract_token_from_request,
    generate_backup_codes,
    generate_csrf_token,
    generate_totp_qr_svg,
    generate_totp_secret,
    get_provisioning_uri,
    hash_backup_codes,
    hash_password,
    needs_rehash,
    set_auth_cookies,
    set_csrf_cookie,
    validate_password_strength,
    verify_backup_code,
    verify_password,
    verify_totp_code,
)
from ..services.audit_service import append_audit_log
from ..services.errors import ApiError

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _issue_session(
    response: Response,
    user: User,
    runtime: RuntimeDep,
    *,
    totp_verified: bool = False,
) -> AuthSessionResponse:
    access_token = runtime.jwt_manager.create_access_token(
        subject=user.id,
        role=user.role,
        username=user.username,
        totp_verified=totp_verified,
    )
    refresh_token = runtime.jwt_manager.create_refresh_token(
        subject=user.id,
        role=user.role,
        username=user.username,
    )
    csrf_token = generate_csrf_token(runtime.settings.jwt_secret)
    set_auth_cookies(
        response,
        access_token,
        refresh_token,
        secure=runtime.settings.cookie_secure,
        samesite=runtime.settings.cookie_samesite,
        access_max_age=runtime.settings.jwt_access_ttl_seconds,
        refresh_max_age=runtime.settings.jwt_refresh_ttl_seconds,
    )
    set_csrf_cookie(
        response,
        csrf_token,
        secure=runtime.settings.cookie_secure,
        samesite=runtime.settings.cookie_samesite,
        max_age=runtime.settings.jwt_refresh_ttl_seconds,
    )
    return AuthSessionResponse(
        user=UserSummary.model_validate(user),
        csrf_token=csrf_token,
        expires_in=runtime.settings.jwt_access_ttl_seconds,
        requires_totp=False,
    )


@router.get("/bootstrap-status")
async def bootstrap_status(db: DbDep) -> dict[str, bool]:
    """Return whether an initial user already exists (safe public onboarding check)."""
    count = (await db.execute(select(func.count(User.id)))).scalar_one()
    return {"has_users": bool(count > 0)}


@router.post("/register", response_model=AuthSessionResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: DbDep,
    runtime: RuntimeDep,
) -> AuthSessionResponse:
    """Register a user; the very first user becomes admin, subsequent users default to viewer."""
    try:
        validate_password_strength(payload.password, min_length=8)
    except ValueError as exc:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            explanation="Choose a stronger password of at least 8 characters without null bytes.",
            code="weak_password",
        ) from exc

    existing = (
        await db.execute(select(User).where(User.username == payload.username))
    ).scalar_one_or_none()
    if existing is not None:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{payload.username}' is already taken.",
            explanation="Pick a different username or sign in with your existing account.",
            code="username_taken",
        )

    if payload.email:
        existing_email = (
            await db.execute(select(User).where(User.email == payload.email))
        ).scalar_one_or_none()
        if existing_email is not None:
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email address is already registered.",
                explanation="Use another email address or sign in to the existing account.",
                code="email_taken",
            )

    total_users = (await db.execute(select(func.count(User.id)))).scalar_one()
    assigned_role = Role.ADMIN.value if total_users == 0 else Role.VIEWER.value

    user = User(
        username=payload.username,
        email=payload.email,
        password_hash=hash_password(payload.password, min_length=8),
        role=assigned_role,
        is_active=True,
        last_login_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.flush()
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="auth.registered",
        resource_type="user",
        resource_id=user.id,
        ip_address=client_ip_from_request(request),
        details={"role": assigned_role, "bootstrap_admin": total_users == 0},
    )
    await db.commit()
    await db.refresh(user)
    return _issue_session(response, user, runtime)


@router.post("/login", response_model=AuthSessionResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: DbDep,
    runtime: RuntimeDep,
) -> AuthSessionResponse:
    """Authenticate with Argon2id password + optional TOTP 2FA and issue HttpOnly cookies."""
    user = (
        await db.execute(select(User).where(User.username == payload.username))
    ).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise ApiError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
            explanation="Check your username and password and try again.",
            code="invalid_credentials",
        )
    if not user.is_active:
        raise ApiError(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled.",
            explanation="This account has been deactivated by an administrator.",
            code="user_inactive",
        )

    totp_verified = False
    if user.totp_enabled:
        if not payload.totp_code:
            raise ApiError(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="TOTP 2FA verification code required.",
                explanation=(
                    "Two-factor authentication is enabled for this account. Enter the 6-digit "
                    "code from your authenticator app or a recovery backup code."
                ),
                code="totp_required",
            )
        secret = (
            runtime.vault.decrypt(f"user_{user.id}", "TOTP_SECRET", user.totp_secret_encrypted)
            if user.totp_secret_encrypted
            else ""
        )
        totp_res = verify_totp_code(secret, payload.totp_code)
        if totp_res.valid:
            totp_verified = True
        else:
            backup_hashes = user.totp_backup_codes_hash or []
            backup_res = verify_backup_code(payload.totp_code, backup_hashes)
            if not backup_res.valid:
                raise ApiError(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=totp_res.reason or "Invalid TOTP 2FA code.",
                    explanation="The 6-digit authenticator or backup code did not match.",
                    code="invalid_totp",
                )
            user.totp_backup_codes_hash = backup_res.remaining_hashes
            totp_verified = True

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password, min_length=8)
    user.last_login_at = datetime.now(timezone.utc)

    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="auth.login",
        resource_type="user",
        resource_id=user.id,
        ip_address=client_ip_from_request(request),
        details={"totp_verified": totp_verified},
    )
    await db.commit()
    await db.refresh(user)
    return _issue_session(response, user, runtime, totp_verified=totp_verified)


@router.post("/refresh", response_model=AuthSessionResponse)
async def refresh_session(
    request: Request,
    response: Response,
    db: DbDep,
    runtime: RuntimeDep,
) -> AuthSessionResponse:
    """Refresh access JWT cookie using the HttpOnly refresh cookie."""
    refresh_token = request.cookies.get(DEFAULT_REFRESH_COOKIE)
    if not refresh_token:
        raise ApiError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing refresh token cookie.",
            explanation="Your session has expired. Sign in again.",
            code="missing_refresh_token",
        )
    try:
        claims = await runtime.jwt_manager.verify_token_async(
            refresh_token, expected_type="refresh"
        )
    except TokenError as exc:
        raise ApiError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc.detail),
            explanation="Your refresh token is invalid or expired. Sign in again.",
            code="invalid_refresh_token",
        ) from exc

    user = await db.get(User, claims.sub)
    if user is None or not user.is_active:
        raise ApiError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is missing or disabled.",
            explanation="Sign in with an active account.",
            code="user_inactive",
        )
    # Rotate refresh token: revoke the consumed refresh JTI so it cannot be replayed.
    runtime.jwt_manager.revoke_jti(claims.jti, expires_at=claims.exp)
    if await db.get(RevokedToken, claims.jti) is None:
        db.add(
            RevokedToken(
                jti=claims.jti,
                user_id=claims.sub,
                expires_at=datetime.fromtimestamp(claims.exp, tz=timezone.utc),
            )
        )
        await db.commit()
    return _issue_session(response, user, runtime)


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    db: DbDep,
    runtime: RuntimeDep,
) -> dict[str, str]:
    """Revoke current access & refresh JWTs and clear HttpOnly session cookies."""
    actor_id: str | None = None
    actor_name = "anonymous"
    actor_role = "viewer"

    for cookie_name, expected_type in (
        (DEFAULT_ACCESS_COOKIE, "access"),
        (DEFAULT_REFRESH_COOKIE, "refresh"),
    ):
        tok = request.cookies.get(cookie_name)
        if not tok and cookie_name == DEFAULT_ACCESS_COOKIE:
            auth_hdr = request.headers.get("authorization", "")
            if auth_hdr.lower().startswith("bearer "):
                tok = auth_hdr.split(" ", 1)[1].strip()
        if not tok:
            continue
        try:
            claims = await runtime.jwt_manager.verify_token_async(tok, expected_type=expected_type)
            actor_id = claims.sub
            actor_name = claims.username or claims.sub
            actor_role = claims.role.value
            runtime.jwt_manager.revoke_jti(claims.jti, expires_at=claims.exp)
            if await db.get(RevokedToken, claims.jti) is None:
                db.add(
                    RevokedToken(
                        jti=claims.jti,
                        user_id=claims.sub,
                        expires_at=datetime.fromtimestamp(claims.exp, tz=timezone.utc),
                    )
                )
        except TokenError:
            continue

    await append_audit_log(
        db,
        actor_id=actor_id,
        actor_username=actor_name,
        actor_role=actor_role,
        action="auth.logout",
        resource_type="session",
        resource_id=actor_id,
        ip_address=client_ip_from_request(request),
    )
    await db.commit()
    clear_auth_cookies(
        response,
        secure=runtime.settings.cookie_secure,
        samesite=runtime.settings.cookie_samesite,
    )
    return {"status": "logged_out"}


@router.get("/session", response_model=SessionStatusResponse)
async def get_session_status(
    request: Request,
    response: Response,
    db: DbDep,
    runtime: RuntimeDep,
) -> SessionStatusResponse:
    """Non-failing session probe returning 200 for both anonymous and signed-in boot."""
    total_users = (await db.execute(select(func.count(User.id)))).scalar_one()
    has_users = bool(total_users > 0)

    raw_access, _source = extract_token_from_request(
        request, access_cookie_name=runtime.jwt_manager.access_cookie_name
    )
    if raw_access:
        try:
            claims = await runtime.jwt_manager.verify_token_async(
                raw_access, expected_type="access"
            )
            user = await db.get(User, claims.sub)
            if user is not None and user.is_active:
                csrf_token = request.cookies.get(runtime.csrf_protector.cookie_name)
                if not csrf_token:
                    csrf_token = generate_csrf_token(runtime.settings.jwt_secret)
                    set_csrf_cookie(
                        response,
                        csrf_token,
                        secure=runtime.settings.cookie_secure,
                        samesite=runtime.settings.cookie_samesite,
                        max_age=runtime.settings.jwt_refresh_ttl_seconds,
                    )
                return SessionStatusResponse(
                    authenticated=True,
                    has_users=has_users,
                    session=AuthSessionResponse(
                        user=UserSummary.model_validate(user),
                        csrf_token=csrf_token,
                        expires_in=runtime.settings.jwt_access_ttl_seconds,
                        requires_totp=False,
                    ),
                )
        except TokenError:
            pass

    refresh_token = request.cookies.get(DEFAULT_REFRESH_COOKIE)
    if refresh_token:
        try:
            claims = await runtime.jwt_manager.verify_token_async(
                refresh_token, expected_type="refresh"
            )
            user = await db.get(User, claims.sub)
            if user is not None and user.is_active:
                runtime.jwt_manager.revoke_jti(claims.jti, expires_at=claims.exp)
                if await db.get(RevokedToken, claims.jti) is None:
                    db.add(
                        RevokedToken(
                            jti=claims.jti,
                            user_id=claims.sub,
                            expires_at=datetime.fromtimestamp(claims.exp, tz=timezone.utc),
                        )
                    )
                    await db.commit()
                session_payload = _issue_session(response, user, runtime)
                return SessionStatusResponse(
                    authenticated=True,
                    has_users=has_users,
                    session=session_payload,
                )
        except TokenError:
            pass

    return SessionStatusResponse(authenticated=False, has_users=has_users, session=None)


@router.get("/me", response_model=AuthSessionResponse)
async def get_me(
    request: Request,
    response: Response,
    user: CurrentUserDep,
    runtime: RuntimeDep,
) -> AuthSessionResponse:
    """Return active user profile and ensure a valid double-submit CSRF cookie."""
    csrf_token = request.cookies.get(runtime.csrf_protector.cookie_name)
    if not csrf_token:
        csrf_token = generate_csrf_token(runtime.settings.jwt_secret)
        set_csrf_cookie(
            response,
            csrf_token,
            secure=runtime.settings.cookie_secure,
            samesite=runtime.settings.cookie_samesite,
            max_age=runtime.settings.jwt_refresh_ttl_seconds,
        )
    return AuthSessionResponse(
        user=UserSummary.model_validate(user),
        csrf_token=csrf_token,
        expires_in=runtime.settings.jwt_access_ttl_seconds,
        requires_totp=False,
    )


@router.post("/totp/setup", response_model=TotpSetupResponse)
async def totp_setup(
    user: CurrentUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> TotpSetupResponse:
    """Generate a new encrypted TOTP secret and provisioning QR SVG (enabled only after verify)."""
    if user.totp_enabled:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TOTP 2FA is already enabled on this account.",
            explanation="Disable your existing 2FA using a valid authenticator or backup code before re-enrolling.",
            code="totp_already_enabled",
        )
    secret = generate_totp_secret()
    uri = get_provisioning_uri(secret, user.username, issuer=runtime.settings.totp_issuer)
    svg = generate_totp_qr_svg(uri)
    svg_data_uri = f"data:image/svg+xml;utf8,{svg}"

    user.totp_secret_encrypted = runtime.vault.encrypt(f"user_{user.id}", "TOTP_SECRET", secret)
    user.totp_enabled = False
    await db.commit()
    return TotpSetupResponse(secret=secret, provisioning_uri=uri, qr_svg_data_uri=svg_data_uri)


@router.post("/totp/verify", response_model=TotpEnableResponse)
async def totp_verify_and_enable(
    payload: TotpVerifyRequest,
    request: Request,
    user: CurrentUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> TotpEnableResponse:
    """Verify a 6-digit TOTP code to activate 2FA and return single-use backup codes."""
    if not user.totp_secret_encrypted:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TOTP setup has not been initiated.",
            explanation="Run TOTP setup first to generate your authenticator QR secret.",
            code="totp_not_initialized",
        )
    secret = runtime.vault.decrypt(f"user_{user.id}", "TOTP_SECRET", user.totp_secret_encrypted)
    result = verify_totp_code(secret, payload.code)
    if not result.valid:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=result.reason or "Invalid TOTP verification code.",
            explanation="Confirm your device clock is synced and enter the current 6-digit code.",
            code="invalid_totp",
        )

    backup_codes = generate_backup_codes(8)
    user.totp_enabled = True
    user.totp_backup_codes_hash = hash_backup_codes(backup_codes)
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="auth.totp_enabled",
        resource_type="user",
        resource_id=user.id,
        ip_address=client_ip_from_request(request),
    )
    await db.commit()
    return TotpEnableResponse(enabled=True, backup_codes=backup_codes)


@router.post("/totp/disable")
async def totp_disable(
    payload: TotpVerifyRequest,
    request: Request,
    user: CurrentUserDep,
    db: DbDep,
    runtime: RuntimeDep,
) -> dict[str, bool]:
    """Disable TOTP 2FA after verifying a current authenticator or backup code."""
    if not user.totp_enabled or not user.totp_secret_encrypted:
        return {"enabled": False}
    secret = runtime.vault.decrypt(f"user_{user.id}", "TOTP_SECRET", user.totp_secret_encrypted)
    totp_res = verify_totp_code(secret, payload.code)
    if not totp_res.valid:
        backup_res = verify_backup_code(payload.code, user.totp_backup_codes_hash or [])
        if not backup_res.valid:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid TOTP or backup code.",
                explanation="Provide a valid 6-digit TOTP code or backup code to disable 2FA.",
                code="invalid_totp",
            )

    user.totp_enabled = False
    user.totp_secret_encrypted = None
    user.totp_backup_codes_hash = None
    await append_audit_log(
        db,
        actor_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        action="auth.totp_disabled",
        resource_type="user",
        resource_id=user.id,
        ip_address=client_ip_from_request(request),
    )
    await db.commit()
    return {"enabled": False}


@router.get("/users", response_model=list[UserSummary])
async def list_users(
    _admin: AdminUserDep,
    db: DbDep,
) -> list[UserSummary]:
    """List all users (admin only)."""
    rows = (await db.execute(select(User).order_by(User.created_at.asc()))).scalars().all()
    return [UserSummary.model_validate(u) for u in rows]


@router.patch("/users/{user_id}/role", response_model=UserSummary)
async def update_user_role(
    user_id: str,
    payload: UserRoleUpdateRequest,
    request: Request,
    admin: AdminUserDep,
    db: DbDep,
) -> UserSummary:
    """Promote or demote a user's RBAC role (admin only)."""
    target = await db.get(User, user_id)
    if target is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
            explanation=f"No user exists with ID {user_id}.",
            code="user_not_found",
        )
    old_role = target.role
    if old_role == Role.ADMIN.value and payload.role != Role.ADMIN.value:
        active_admins = (
            await db.execute(
                select(func.count(User.id)).where(
                    User.role == Role.ADMIN.value, User.is_active.is_(True)
                )
            )
        ).scalar_one()
        if active_admins <= 1:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot demote the last active administrator.",
                explanation="Promote another user to admin before lowering this account's role.",
                code="last_admin_protected",
            )
    target.role = payload.role
    await append_audit_log(
        db,
        actor_id=admin.id,
        actor_username=admin.username,
        actor_role=admin.role,
        action="auth.role_updated",
        resource_type="user",
        resource_id=target.id,
        ip_address=client_ip_from_request(request),
        details={"old_role": old_role, "new_role": payload.role},
    )
    await db.commit()
    await db.refresh(target)
    return UserSummary.model_validate(target)
