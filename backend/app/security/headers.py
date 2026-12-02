"""HTTP security headers ASGI middleware and strict CORS allowlist builder."""

from __future__ import annotations

from collections.abc import Sequence
import json
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel

DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "object-src 'none'"
)


class SecurityHeadersConfig(BaseModel):
    """Hardened HTTP response headers policy."""

    csp: str = DEFAULT_CSP
    enable_hsts: bool = True
    hsts: str = "max-age=31536000; includeSubDomains"
    x_content_type_options: str = "nosniff"
    x_frame_options: str | None = "DENY"
    referrer_policy: str = "strict-origin-when-cross-origin"
    permissions_policy: str = "camera=(), microphone=(), geolocation=(), payment=()"
    cross_origin_opener_policy: str = "same-origin"

    def header_pairs(self) -> list[tuple[bytes, bytes]]:
        """Render configured security headers as ASGI byte pairs."""
        pairs: list[tuple[bytes, bytes]] = [
            (b"content-security-policy", self.csp.encode("latin-1")),
            (b"x-content-type-options", self.x_content_type_options.encode("latin-1")),
            (b"referrer-policy", self.referrer_policy.encode("latin-1")),
            (b"permissions-policy", self.permissions_policy.encode("latin-1")),
            (b"cross-origin-opener-policy", self.cross_origin_opener_policy.encode("latin-1")),
        ]
        if self.x_frame_options:
            pairs.append((b"x-frame-options", self.x_frame_options.encode("latin-1")))
        if self.enable_hsts:
            pairs.append((b"strict-transport-security", self.hsts.encode("latin-1")))
        return pairs


def parse_embed_origins(raw_origins: str | Sequence[str]) -> list[str]:
    """Parse and strictly validate space-separated iframe embed origins for CSP frame-ancestors."""
    tokens = raw_origins.split() if isinstance(raw_origins, str) else list(raw_origins)
    cleaned: list[str] = []
    for raw_token in tokens:
        origin = raw_token.strip().rstrip("/")
        if not origin:
            continue
        if any(ch in origin for ch in (";", ",", "*", "@")) or any(ch.isspace() for ch in origin):
            raise ValueError(
                f"Invalid ALLOW_EMBED_ORIGINS entry {raw_token!r}: must be an exact http(s)://host[:port] origin."
            )
        parsed = urlsplit(origin)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
            raise ValueError(
                f"Invalid ALLOW_EMBED_ORIGINS entry {raw_token!r}: must be http(s)://host[:port]."
            )
        if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError(
                f"ALLOW_EMBED_ORIGINS entry {raw_token!r} must not contain credentials, path, query, or fragment."
            )
        # Validate port range/syntax if present
        _ = parsed.port
        normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        if normalized not in cleaned:
            cleaned.append(normalized)
    return cleaned


def build_security_headers_config(
    *,
    enable_hsts: bool = True,
    allow_embed_origins: str | Sequence[str] = "",
) -> SecurityHeadersConfig:
    """Build SecurityHeadersConfig, keeping DENY/frame-ancestors 'none' unless embed origins are explicitly set."""
    origins = parse_embed_origins(allow_embed_origins)
    if not origins:
        return SecurityHeadersConfig(enable_hsts=enable_hsts)
    frame_ancestors = f"frame-ancestors 'self' {' '.join(origins)}"
    csp = DEFAULT_CSP.replace("frame-ancestors 'none'", frame_ancestors, 1)
    return SecurityHeadersConfig(
        csp=csp,
        enable_hsts=enable_hsts,
        x_frame_options=None,
    )


class SecurityHeadersMiddleware:
    """Pure ASGI middleware appending hardened security headers to every HTTP response."""

    def __init__(
        self,
        app: Any,
        config: SecurityHeadersConfig | None = None,
    ) -> None:
        self.app = app
        self.config = config or SecurityHeadersConfig()
        self._encoded_headers = self.config.header_pairs()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers", []))
                existing_names = {k.lower() for k, _ in raw_headers}
                for key_bytes, val_bytes in self._encoded_headers:
                    if key_bytes not in existing_names:
                        raw_headers.append((key_bytes, val_bytes))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def build_cors_config(
    allowed_origins: Sequence[str],
    *,
    allow_credentials: bool = True,
    allow_methods: Sequence[str] = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"),
    allow_headers: Sequence[str] = (
        "Authorization",
        "Content-Type",
        "X-CSRF-Token",
        "X-Federation-Token",
        "X-Requested-With",
    ),
    expose_headers: Sequence[str] = ("X-RateLimit-Limit", "X-RateLimit-Remaining", "Retry-After"),
    max_age: int = 600,
) -> dict[str, Any]:
    """Validate an explicit CORS origin allowlist and return FastAPI CORSMiddleware kwargs."""
    cleaned: list[str] = []
    for raw_origin in allowed_origins:
        origin = raw_origin.strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            if allow_credentials:
                raise ValueError("Wildcard CORS origin '*' cannot be combined with allow_credentials=True.")
            cleaned.append(origin)
            continue
        parsed = urlsplit(origin)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid CORS origin {raw_origin!r}: must be http(s)://host[:port].")
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment or "*" in parsed.netloc:
            raise ValueError(f"CORS origin {raw_origin!r} must not include path, query, fragment, or wildcards.")
        normalized = f"{parsed.scheme}://{parsed.netloc}"
        if normalized not in cleaned:
            cleaned.append(normalized)

    return {
        "allow_origins": cleaned,
        "allow_credentials": allow_credentials,
        "allow_methods": list(allow_methods),
        "allow_headers": list(allow_headers),
        "expose_headers": list(expose_headers),
        "max_age": max_age,
    }


class _BodyTooLargeError(Exception):
    """Internal sentinel raised when streamed request body exceeds max_bytes."""


class MaxBodySizeMiddleware:
    """Pure ASGI middleware enforcing an upper bound on HTTP request body size (Content-Length + streaming)."""

    def __init__(self, app: Any, *, max_bytes: int) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer.")
        self.app = app
        self.max_bytes = int(max_bytes)

    async def _send_413(self, send: Any) -> None:
        body = json.dumps(
            {
                "detail": f"Request body exceeds maximum allowed size of {self.max_bytes} bytes.",
                "explanation": "Reduce the uploaded notebook or payload size and try again.",
                "code": "payload_too_large",
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        for key, val in scope.get("headers", []):
            if key.lower() == b"content-length":
                try:
                    if int(val.decode("ascii").strip()) > self.max_bytes:
                        await self._send_413(send)
                        return
                except ValueError:
                    pass
                break

        received = 0
        response_started = False

        async def guarded_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body", b"")
                received += len(chunk)
                if received > self.max_bytes:
                    raise _BodyTooLargeError()
            return message

        async def tracked_send(message: dict[str, Any]) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, guarded_receive, tracked_send)
        except _BodyTooLargeError:
            if not response_started:
                await self._send_413(send)
