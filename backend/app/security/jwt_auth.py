"""Short-lived JWT auth, HttpOnly cookie helpers, RBAC roles, and token revocation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from enum import Enum
import inspect
import secrets
import threading
import time
from typing import Any, Literal

from fastapi import HTTPException, Request, Response, status
import jwt
from jwt import InvalidTokenError
from pydantic import BaseModel, Field

DEFAULT_ACCESS_COOKIE = "ipynb_access_token"
DEFAULT_REFRESH_COOKIE = "ipynb_refresh_token"
_ALLOWED_HMAC_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
_MIN_SECRET_LENGTH = 16


class Role(str, Enum):
    """Explicit RBAC roles for control-plane access."""

    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"


ROLE_HIERARCHY: dict[Role, int] = {
    Role.VIEWER: 1,
    Role.OPERATOR: 2,
    Role.ADMIN: 3,
}


class TokenClaims(BaseModel):
    """Verified JWT payload model."""

    sub: str
    role: Role
    jti: str
    token_type: Literal["access", "refresh"] = "access"
    iat: int
    exp: int
    iss: str | None = None
    aud: str | None = None
    username: str | None = None
    totp_verified: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)


class TokenError(HTTPException):
    """Authentication/authorization failure raised by JWT validation."""

    def __init__(self, detail: str, status_code: int = status.HTTP_401_UNAUTHORIZED) -> None:
        super().__init__(
            status_code=status_code,
            detail=detail,
            headers={"WWW-Authenticate": "Bearer"} if status_code == status.HTTP_401_UNAUTHORIZED else None,
        )


class TokenRevokedError(TokenError):
    """Raised when a valid JWT has been explicitly revoked."""

    def __init__(self, detail: str = "Token has been revoked.") -> None:
        super().__init__(detail=detail, status_code=status.HTTP_401_UNAUTHORIZED)


class InsufficientRoleError(TokenError):
    """Raised when an authenticated principal lacks required RBAC privileges."""

    def __init__(self, detail: str = "Insufficient permissions for this action.") -> None:
        super().__init__(detail=detail, status_code=status.HTTP_403_FORBIDDEN)


def _normalize_role(role: Role | str) -> Role:
    if isinstance(role, Role):
        return role
    try:
        return Role(str(role).strip().lower())
    except ValueError as exc:
        raise TokenError(f"Unsupported role: {role!r}") from exc


def role_allows(
    user_role: Role | str,
    allowed_roles: Sequence[Role | str],
    *,
    hierarchical: bool = False,
) -> bool:
    """Check whether user_role satisfies allowed_roles (explicit or hierarchical)."""
    normalized_user = _normalize_role(user_role)
    normalized_allowed = [_normalize_role(item) for item in allowed_roles]
    if not normalized_allowed:
        return False
    if not hierarchical:
        return normalized_user in normalized_allowed
    min_level = min(ROLE_HIERARCHY[item] for item in normalized_allowed)
    return ROLE_HIERARCHY[normalized_user] >= min_level


def has_minimum_role(user_role: Role | str, minimum_role: Role | str) -> bool:
    """Return True if user_role meets or exceeds minimum_role in the RBAC hierarchy."""
    return ROLE_HIERARCHY[_normalize_role(user_role)] >= ROLE_HIERARCHY[_normalize_role(minimum_role)]


class InMemoryTokenBlocklist:
    """Thread-safe in-memory JTI revocation store with automatic expiry pruning."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._revoked: dict[str, float] = {}

    def revoke(self, jti: str, expires_at: int | float | datetime | None = None) -> None:
        """Record a token ID as revoked until its expiration timestamp."""
        if not jti:
            raise ValueError("jti must be non-empty.")
        if isinstance(expires_at, datetime):
            exp_ts = expires_at.timestamp()
        elif expires_at is None:
            exp_ts = time.time() + 86400 * 7
        else:
            exp_ts = float(expires_at)

        with self._lock:
            self._prune_locked(now=time.time())
            self._revoked[jti] = exp_ts

    def is_revoked(self, jti: str) -> bool:
        """Return True if jti is currently present and unexpired in the blocklist."""
        if not jti:
            return True
        now = time.time()
        with self._lock:
            exp_ts = self._revoked.get(jti)
            if exp_ts is None:
                return False
            if exp_ts < now:
                self._revoked.pop(jti, None)
                return False
            return True

    def prune_expired(self) -> int:
        """Remove expired JTIs and return the count removed."""
        with self._lock:
            return self._prune_locked(now=time.time())

    def size(self) -> int:
        """Return active revoked token count after pruning."""
        with self._lock:
            self._prune_locked(now=time.time())
            return len(self._revoked)

    def _prune_locked(self, *, now: float) -> int:
        expired = [key for key, exp_ts in self._revoked.items() if exp_ts < now]
        for key in expired:
            self._revoked.pop(key, None)
        return len(expired)


RevocationHook = Callable[[str], bool | Awaitable[bool]]


class JWTManager:
    """Issues, verifies, and revokes short-lived JWTs with RBAC FastAPI dependencies."""

    def __init__(
        self,
        secret_key: str,
        *,
        issuer: str = "ipynb-hosting-server",
        audience: str = "ipynb-hosting-api",
        access_ttl_seconds: int = 900,
        refresh_ttl_seconds: int = 604800,
        algorithm: str = "HS256",
        access_cookie_name: str = DEFAULT_ACCESS_COOKIE,
        refresh_cookie_name: str = DEFAULT_REFRESH_COOKIE,
        blocklist: InMemoryTokenBlocklist | None = None,
        revocation_hook: RevocationHook | None = None,
    ) -> None:
        if not isinstance(secret_key, str) or len(secret_key.encode("utf-8")) < _MIN_SECRET_LENGTH:
            raise ValueError(f"JWT secret_key must be at least {_MIN_SECRET_LENGTH} bytes long.")
        if algorithm not in _ALLOWED_HMAC_ALGORITHMS:
            raise ValueError(f"Unsupported JWT algorithm {algorithm!r}; allowed: {sorted(_ALLOWED_HMAC_ALGORITHMS)}")
        if access_ttl_seconds <= 0 or refresh_ttl_seconds <= 0:
            raise ValueError("Token TTL values must be positive integers.")

        self.secret_key = secret_key
        self.issuer = issuer
        self.audience = audience
        self.access_ttl_seconds = access_ttl_seconds
        self.refresh_ttl_seconds = refresh_ttl_seconds
        self.algorithm = algorithm
        self.access_cookie_name = access_cookie_name
        self.refresh_cookie_name = refresh_cookie_name
        self.blocklist = blocklist if blocklist is not None else InMemoryTokenBlocklist()
        self.revocation_hook = revocation_hook

    def create_access_token(
        self,
        subject: str,
        role: Role | str,
        *,
        username: str | None = None,
        totp_verified: bool = False,
        ttl_seconds: int | None = None,
        extra_claims: Mapping[str, Any] | None = None,
    ) -> str:
        """Create a short-lived signed access JWT."""
        return self._create_token(
            subject=subject,
            role=role,
            kind="access",
            ttl_seconds=ttl_seconds if ttl_seconds is not None else self.access_ttl_seconds,
            username=username,
            totp_verified=totp_verified,
            extra_claims=extra_claims,
        )

    def create_refresh_token(
        self,
        subject: str,
        role: Role | str,
        *,
        username: str | None = None,
        ttl_seconds: int | None = None,
    ) -> str:
        """Create a signed refresh JWT."""
        return self._create_token(
            subject=subject,
            role=role,
            kind="refresh",
            ttl_seconds=ttl_seconds if ttl_seconds is not None else self.refresh_ttl_seconds,
            username=username,
            totp_verified=False,
            extra_claims=None,
        )

    def _create_token(
        self,
        *,
        subject: str,
        role: Role | str,
        kind: Literal["access", "refresh"],
        ttl_seconds: int,
        username: str | None,
        totp_verified: bool,
        extra_claims: Mapping[str, Any] | None,
    ) -> str:
        if not subject or not str(subject).strip():
            raise ValueError("JWT subject must be non-empty.")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")

        normalized_role = _normalize_role(role)
        now = int(datetime.now(UTC).timestamp())
        payload: dict[str, Any] = {
            "sub": str(subject),
            "role": normalized_role.value,
            "jti": secrets.token_hex(16),
            "token_type": kind,
            "iat": now,
            "nbf": now,
            "exp": now + int(ttl_seconds),
            "iss": self.issuer,
            "aud": self.audience,
            "totp_verified": bool(totp_verified),
        }
        if username is not None:
            payload["username"] = username
        if extra_claims:
            reserved = {"sub", "role", "jti", "token_type", "iat", "nbf", "exp", "iss", "aud"}
            for key, value in extra_claims.items():
                if key not in reserved:
                    payload[key] = value
        return jwt.encode(payload, self.secret_key, algorithm=self.algorithm)

    def _decode_and_build_claims(
        self,
        token: str,
        *,
        expected_type: Literal["access", "refresh"] | None = "access",
    ) -> TokenClaims:
        if not isinstance(token, str) or not token.strip():
            raise TokenError("Missing authentication token.")
        try:
            header = jwt.get_unverified_header(token)
        except InvalidTokenError as exc:
            raise TokenError("Malformed authentication token header.") from exc

        alg = header.get("alg")
        if alg != self.algorithm:
            raise TokenError("Token signing algorithm is not permitted.")

        try:
            decoded = jwt.decode(
                token,
                self.secret_key,
                algorithms=[self.algorithm],
                issuer=self.issuer,
                audience=self.audience,
                options={
                    "require": ["exp", "iat", "sub", "jti", "role", "token_type"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iat": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise TokenError("Authentication token has expired.") from exc
        except InvalidTokenError as exc:
            raise TokenError("Invalid authentication token.") from exc

        token_type = decoded.get("token_type")
        if expected_type is not None and token_type != expected_type:
            raise TokenError(f"Expected {expected_type} token, received {token_type!r}.")
        if token_type not in ("access", "refresh"):
            raise TokenError("Invalid token_type claim.")

        role = _normalize_role(decoded["role"])
        known_keys = {
            "sub",
            "role",
            "jti",
            "token_type",
            "iat",
            "nbf",
            "exp",
            "iss",
            "aud",
            "username",
            "totp_verified",
        }
        extra = {k: v for k, v in decoded.items() if k not in known_keys}
        return TokenClaims(
            sub=str(decoded["sub"]),
            role=role,
            jti=str(decoded["jti"]),
            token_type=token_type,
            iat=int(decoded["iat"]),
            exp=int(decoded["exp"]),
            iss=decoded.get("iss"),
            aud=decoded.get("aud"),
            username=decoded.get("username"),
            totp_verified=bool(decoded.get("totp_verified", False)),
            extra=extra,
        )

    def verify_token(
        self,
        token: str,
        *,
        expected_type: Literal["access", "refresh"] | None = "access",
    ) -> TokenClaims:
        """Synchronously verify JWT signature, claims, and revocation status."""
        claims = self._decode_and_build_claims(token, expected_type=expected_type)
        if self.blocklist.is_revoked(claims.jti):
            raise TokenRevokedError()
        if self.revocation_hook is not None:
            result = self.revocation_hook(claims.jti)
            if inspect.isawaitable(result):
                raise RuntimeError("Async revocation_hook requires verify_token_async().")
            if result:
                raise TokenRevokedError()
        return claims

    async def verify_token_async(
        self,
        token: str,
        *,
        expected_type: Literal["access", "refresh"] | None = "access",
    ) -> TokenClaims:
        """Asynchronously verify JWT signature, claims, and sync/async revocation hook."""
        claims = self._decode_and_build_claims(token, expected_type=expected_type)
        if self.blocklist.is_revoked(claims.jti):
            raise TokenRevokedError()
        if self.revocation_hook is not None:
            result = self.revocation_hook(claims.jti)
            if inspect.isawaitable(result):
                result = await result
            if result:
                raise TokenRevokedError()
        return claims

    def revoke_token(self, token: str) -> str:
        """Verify token signature and add its JTI to the blocklist until expiry."""
        claims = self._decode_and_build_claims(token, expected_type=None)
        self.blocklist.revoke(claims.jti, expires_at=claims.exp)
        return claims.jti

    def revoke_jti(self, jti: str, expires_at: int | float | datetime | None = None) -> None:
        """Revoke a token directly by its JTI."""
        self.blocklist.revoke(jti, expires_at=expires_at)

    async def get_current_claims(self, request: Request) -> TokenClaims:
        """FastAPI dependency extracting and validating the current access token."""
        token, _source = extract_token_from_request(request, access_cookie_name=self.access_cookie_name)
        if not token:
            raise TokenError("Authentication credentials were not provided.")
        return await self.verify_token_async(token, expected_type="access")

    async def get_current_claims_optional(self, request: Request) -> TokenClaims | None:
        """FastAPI dependency returning verified claims if credentials are present, else None."""
        token, _source = extract_token_from_request(request, access_cookie_name=self.access_cookie_name)
        if not token:
            return None
        return await self.verify_token_async(token, expected_type="access")

    def require_roles(
        self,
        *allowed_roles: Role | str,
        hierarchical: bool = False,
    ) -> Callable[[Request], Awaitable[TokenClaims]]:
        """Create a FastAPI dependency enforcing that the caller holds an allowed role."""
        normalized_roles = tuple(_normalize_role(item) for item in allowed_roles)
        if not normalized_roles:
            raise ValueError("require_roles() requires at least one allowed role.")

        async def _dependency(request: Request) -> TokenClaims:
            claims = await self.get_current_claims(request)
            if not role_allows(claims.role, normalized_roles, hierarchical=hierarchical):
                raise InsufficientRoleError(
                    f"Role '{claims.role.value}' is not authorized; requires one of {[r.value for r in normalized_roles]}."
                )
            return claims

        return _dependency

    def require_min_role(self, minimum_role: Role | str) -> Callable[[Request], Awaitable[TokenClaims]]:
        """Create a FastAPI dependency enforcing minimum hierarchical role (viewer < operator < admin)."""
        min_role = _normalize_role(minimum_role)

        async def _dependency(request: Request) -> TokenClaims:
            claims = await self.get_current_claims(request)
            if not has_minimum_role(claims.role, min_role):
                raise InsufficientRoleError(
                    f"Role '{claims.role.value}' is insufficient; requires at least '{min_role.value}'."
                )
            return claims

        return _dependency


def extract_token_from_request(
    request: Request,
    *,
    access_cookie_name: str = DEFAULT_ACCESS_COOKIE,
) -> tuple[str | None, Literal["bearer", "cookie", "none"]]:
    """Extract access JWT from Authorization Bearer header or HttpOnly cookie."""
    auth_header = request.headers.get("authorization")
    if auth_header:
        parts = auth_header.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip(), "bearer"

    cookie_token = request.cookies.get(access_cookie_name)
    if cookie_token and cookie_token.strip():
        return cookie_token.strip(), "cookie"

    return None, "none"


def set_auth_cookies(
    response: Response,
    access_token: str,
    refresh_token: str | None = None,
    *,
    secure: bool = True,
    samesite: Literal["lax", "strict", "none"] = "lax",
    access_max_age: int = 900,
    refresh_max_age: int = 604800,
    access_cookie_name: str = DEFAULT_ACCESS_COOKIE,
    refresh_cookie_name: str = DEFAULT_REFRESH_COOKIE,
    domain: str | None = None,
    path: str = "/",
) -> None:
    """Attach HttpOnly, SameSite, and Secure auth cookies onto a FastAPI response."""
    if samesite == "none" and not secure:
        raise ValueError("SameSite='none' cookies require secure=True.")

    response.set_cookie(
        key=access_cookie_name,
        value=access_token,
        max_age=access_max_age,
        httponly=True,
        secure=secure,
        samesite=samesite,
        domain=domain,
        path=path,
    )
    if refresh_token is not None:
        response.set_cookie(
            key=refresh_cookie_name,
            value=refresh_token,
            max_age=refresh_max_age,
            httponly=True,
            secure=secure,
            samesite=samesite,
            domain=domain,
            path=path,
        )


def clear_auth_cookies(
    response: Response,
    *,
    secure: bool = True,
    samesite: Literal["lax", "strict", "none"] = "lax",
    access_cookie_name: str = DEFAULT_ACCESS_COOKIE,
    refresh_cookie_name: str = DEFAULT_REFRESH_COOKIE,
    domain: str | None = None,
    path: str = "/",
) -> None:
    """Clear HttpOnly auth cookies cleanly."""
    for name in (access_cookie_name, refresh_cookie_name):
        response.delete_cookie(
            key=name,
            path=path,
            domain=domain,
            secure=secure,
            httponly=True,
            samesite=samesite,
        )
