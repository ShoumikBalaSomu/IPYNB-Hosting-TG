"""Sliding-window rate limiter with FastAPI dependency and pure ASGI middleware."""

from __future__ import annotations

from collections import deque
from collections.abc import Awaitable, Callable, Sequence
import json
import math
import threading
import time
from typing import Any

from fastapi import HTTPException, Request, status
from pydantic import BaseModel


class RateLimitRule(BaseModel):
    """Rate limit threshold over a sliding time window."""

    requests: int
    window_seconds: int
    scope: str = "default"


class RateLimitDecision(BaseModel):
    """Result of checking a single client key against a RateLimitRule."""

    allowed: bool
    limit: int
    remaining: int
    reset_after_seconds: float
    retry_after_seconds: int


class InMemorySlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter backed by per-key timestamp deques."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[float]] = {}

    def check(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        """Record an attempt if permitted and return quota metadata."""
        if rule.requests <= 0 or rule.window_seconds <= 0:
            raise ValueError("RateLimitRule requests and window_seconds must be positive.")
        now = float(self._clock())
        cutoff = now - float(rule.window_seconds)
        bucket_key = (rule.scope, key)

        with self._lock:
            dq = self._buckets.get(bucket_key)
            if dq is None:
                dq = deque()
                self._buckets[bucket_key] = dq

            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= rule.requests:
                oldest = dq[0]
                reset_after = max(0.0, (oldest + rule.window_seconds) - now)
                return RateLimitDecision(
                    allowed=False,
                    limit=rule.requests,
                    remaining=0,
                    reset_after_seconds=round(reset_after, 3),
                    retry_after_seconds=max(1, math.ceil(reset_after)),
                )

            dq.append(now)
            remaining = max(0, rule.requests - len(dq))
            reset_after = max(0.0, (dq[0] + rule.window_seconds) - now) if dq else float(rule.window_seconds)
            return RateLimitDecision(
                allowed=True,
                limit=rule.requests,
                remaining=remaining,
                reset_after_seconds=round(reset_after, 3),
                retry_after_seconds=0,
            )

    def reset(self, key: str | None = None, scope: str | None = None) -> None:
        """Clear stored rate-limit windows globally or filtered by key/scope."""
        with self._lock:
            if key is None and scope is None:
                self._buckets.clear()
                return
            to_delete = [
                b_key
                for b_key in self._buckets
                if (scope is None or b_key[0] == scope) and (key is None or b_key[1] == key)
            ]
            for b_key in to_delete:
                self._buckets.pop(b_key, None)


def extract_client_ip(request: Request, *, trust_proxy: bool = False) -> str:
    """Extract client IP safely, only reading X-Forwarded-For when behind a trusted proxy."""
    if trust_proxy:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            first_ip = xff.split(",", 1)[0].strip()
            if first_ip:
                return first_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit_dependency(
    limiter: InMemorySlidingWindowRateLimiter,
    rule: RateLimitRule,
    *,
    trust_proxy: bool = False,
    key_func: Callable[[Request], str] | None = None,
) -> Callable[[Request], Awaitable[RateLimitDecision]]:
    """Create a FastAPI route dependency enforcing a sliding-window rate limit."""

    async def _dependency(request: Request) -> RateLimitDecision:
        client_key = key_func(request) if key_func is not None else extract_client_ip(request, trust_proxy=trust_proxy)
        decision = limiter.check(client_key, rule)
        if not decision.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded for {rule.scope}; retry in {decision.retry_after_seconds}s.",
                headers={
                    "Retry-After": str(decision.retry_after_seconds),
                    "X-RateLimit-Limit": str(decision.limit),
                    "X-RateLimit-Remaining": "0",
                },
            )
        return decision

    return _dependency


class RateLimitMiddleware:
    """Pure ASGI middleware applying route-prefix sliding-window limits (auth/login/upload)."""

    def __init__(
        self,
        app: Any,
        *,
        limiter: InMemorySlidingWindowRateLimiter | None = None,
        route_rules: Sequence[tuple[str, RateLimitRule]] = (),
        default_rule: RateLimitRule | None = None,
        trust_proxy: bool = False,
        exempt_paths: Sequence[str] = ("/health", "/api/health"),
    ) -> None:
        self.app = app
        self.limiter = limiter or InMemorySlidingWindowRateLimiter()
        # Longest prefix matches first
        self.route_rules = sorted(route_rules, key=lambda item: len(item[0]), reverse=True)
        self.default_rule = default_rule
        self.trust_proxy = trust_proxy
        self.exempt_paths = frozenset(exempt_paths)

    def _match_rule(self, path: str) -> RateLimitRule | None:
        if path in self.exempt_paths:
            return None
        for prefix, rule in self.route_rules:
            if path.startswith(prefix):
                return rule
        return self.default_rule

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        rule = self._match_rule(request.url.path)
        if rule is None:
            await self.app(scope, receive, send)
            return

        client_key = extract_client_ip(request, trust_proxy=self.trust_proxy)
        decision = self.limiter.check(client_key, rule)
        if not decision.allowed:
            body = json.dumps(
                {
                    "detail": f"Rate limit exceeded for {rule.scope}.",
                    "explanation": f"Too many requests; wait {decision.retry_after_seconds} seconds before retrying.",
                }
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": status.HTTP_429_TOO_MANY_REQUESTS,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"retry-after", str(decision.retry_after_seconds).encode("ascii")),
                        (b"x-ratelimit-limit", str(decision.limit).encode("ascii")),
                        (b"x-ratelimit-remaining", b"0"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        async def send_with_ratelimit_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(
                    [
                        (b"x-ratelimit-limit", str(decision.limit).encode("ascii")),
                        (b"x-ratelimit-remaining", str(decision.remaining).encode("ascii")),
                    ]
                )
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_ratelimit_headers)
