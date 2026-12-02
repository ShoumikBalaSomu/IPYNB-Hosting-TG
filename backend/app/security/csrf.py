"""Double-submit cookie and custom-header CSRF validation middleware and dependency."""

from __future__ import annotations

from collections.abc import Sequence
import hashlib
import hmac
import json
import secrets
from typing import Any, Literal

from fastapi import HTTPException, Request, Response, status

from .jwt_auth import DEFAULT_ACCESS_COOKIE, DEFAULT_REFRESH_COOKIE

DEFAULT_CSRF_COOKIE = "ipynb_csrf_token"
DEFAULT_CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class CSRFValidationError(HTTPException):
    """Raised when a mutating browser request fails CSRF verification."""

    def __init__(self, detail: str = "CSRF token missing or invalid.") -> None:
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def _sign_nonce(nonce: str, secret_key: str) -> str:
    mac = hmac.new(secret_key.encode("utf-8"), nonce.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{nonce}.{mac}"


def generate_csrf_token(secret_key: str | None = None) -> str:
    """Generate a high-entropy CSRF token, optionally HMAC-signed to block cookie tossing."""
    nonce = secrets.token_urlsafe(32)
    if secret_key:
        return _sign_nonce(nonce, secret_key)
    return nonce


def verify_csrf_tokens(
    cookie_token: str | None,
    header_token: str | None,
    *,
    secret_key: str | None = None,
) -> bool:
    """Verify matching double-submit CSRF tokens using constant-time comparison."""
    if not cookie_token or not header_token:
        return False
    cookie_val = cookie_token.strip()
    header_val = header_token.strip()
    if len(cookie_val) < 16 or len(header_val) < 16:
        return False
    if not hmac.compare_digest(cookie_val, header_val):
        return False
    if secret_key:
        if "." not in cookie_val:
            return False
        nonce, provided_sig = cookie_val.rsplit(".", 1)
        if not nonce or not provided_sig:
            return False
        expected = _sign_nonce(nonce, secret_key)
        return hmac.compare_digest(cookie_val, expected)
    return True


def set_csrf_cookie(
    response: Response,
    token: str,
    *,
    cookie_name: str = DEFAULT_CSRF_COOKIE,
    secure: bool = True,
    samesite: Literal["lax", "strict", "none"] = "lax",
    max_age: int = 86400,
    path: str = "/",
    domain: str | None = None,
) -> str:
    """Set non-HttpOnly double-submit CSRF cookie so same-origin SPA clients can echo it."""
    if samesite == "none" and not secure:
        raise ValueError("SameSite='none' cookies require secure=True.")
    response.set_cookie(
        key=cookie_name,
        value=token,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite=samesite,
        path=path,
        domain=domain,
    )
    return token


class CSRFProtector:
    """Configurable CSRF validation policy usable as a FastAPI dependency or via ASGI middleware."""

    def __init__(
        self,
        *,
        secret_key: str | None = None,
        cookie_name: str = DEFAULT_CSRF_COOKIE,
        header_name: str = DEFAULT_CSRF_HEADER,
        auth_cookie_names: Sequence[str] = (DEFAULT_ACCESS_COOKIE, DEFAULT_REFRESH_COOKIE),
        exempt_paths: Sequence[str] = (),
        exempt_prefixes: Sequence[str] = (),
        allow_bearer_without_cookies: bool = True,
        machine_header_names: Sequence[str] = ("X-Federation-Token", "X-Node-Token"),
    ) -> None:
        self.secret_key = secret_key
        self.cookie_name = cookie_name
        self.header_name = header_name
        self.auth_cookie_names = tuple(auth_cookie_names)
        self.exempt_paths = frozenset(exempt_paths)
        self.exempt_prefixes = tuple(exempt_prefixes)
        self.allow_bearer_without_cookies = allow_bearer_without_cookies
        self.machine_header_names = tuple(h.lower() for h in machine_header_names)

    def is_exempt_request(self, request: Request) -> bool:
        """Determine whether a request bypasses CSRF verification."""
        if request.method.upper() in SAFE_METHODS:
            return True

        path = request.url.path
        if path in self.exempt_paths or any(path.startswith(prefix) for prefix in self.exempt_prefixes):
            return True

        has_auth_cookie = any(bool(request.cookies.get(name)) for name in self.auth_cookie_names)
        if not has_auth_cookie and self.allow_bearer_without_cookies:
            auth_header = request.headers.get("authorization", "")
            if auth_header.lower().startswith("bearer ") and len(auth_header) > 7:
                return True
            if any(bool(request.headers.get(h)) for h in self.machine_header_names):
                return True

        return False

    def validate_request(self, request: Request) -> None:
        """Validate CSRF double-submit token for mutating requests."""
        if self.is_exempt_request(request):
            return

        cookie_token = request.cookies.get(self.cookie_name)
        header_token = request.headers.get(self.header_name)
        if not verify_csrf_tokens(cookie_token, header_token, secret_key=self.secret_key):
            raise CSRFValidationError(
                f"CSRF validation failed: missing or mismatched {self.header_name} header and {self.cookie_name} cookie."
            )


class CSRFMiddleware:
    """Pure ASGI CSRF middleware that skips WebSockets and safe HTTP methods cleanly."""

    def __init__(self, app: Any, protector: CSRFProtector | None = None, **protector_kwargs: Any) -> None:
        self.app = app
        self.protector = protector or CSRFProtector(**protector_kwargs)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        try:
            self.protector.validate_request(request)
        except CSRFValidationError as exc:
            body = json.dumps(
                {
                    "detail": exc.detail,
                    "explanation": "Cross-site request forgery protection blocked this state-changing request.",
                }
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": exc.status_code,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)
