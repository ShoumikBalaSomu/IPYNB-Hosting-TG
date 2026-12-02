"""Security tests for HTTP headers, CORS, CSRF double-submit, rate limiting, and audit chain."""

from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, Response
from fastapi.testclient import TestClient
import pytest

from backend.app.security import (
    DEFAULT_CSRF_COOKIE,
    DEFAULT_CSRF_HEADER,
    AuditChain,
    CSRFMiddleware,
    CSRFProtector,
    InMemorySlidingWindowRateLimiter,
    RateLimitMiddleware,
    RateLimitRule,
    SecurityHeadersConfig,
    SecurityHeadersMiddleware,
    build_cors_config,
    generate_csrf_token,
    rate_limit_dependency,
    set_csrf_cookie,
)


class TestSecurityHeadersAndCORS:
    def test_security_headers_middleware_and_cors_validation(self) -> None:
        app = FastAPI()
        app.add_middleware(
            SecurityHeadersMiddleware,
            config=SecurityHeadersConfig(enable_hsts=True),
        )

        @app.get("/ping")
        def ping() -> dict[str, bool]:
            return {"ok": True}

        client = TestClient(app)
        resp = client.get("/ping")
        assert resp.status_code == 200
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in resp.headers["content-security-policy"]
        assert "max-age=31536000" in resp.headers["strict-transport-security"]
        assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"

        cors = build_cors_config(["http://localhost:5173/", "https://app.example.com"])
        assert cors["allow_origins"] == ["http://localhost:5173", "https://app.example.com"]
        assert cors["allow_credentials"] is True

        with pytest.raises(ValueError):
            build_cors_config(["*"], allow_credentials=True)
        with pytest.raises(ValueError):
            build_cors_config(["https://*.example.com"])


class TestCSRFProtection:
    def test_double_submit_signed_csrf_middleware(self, ephemeral_jwt_secret: str) -> None:
        protector = CSRFProtector(
            secret_key=ephemeral_jwt_secret,
            exempt_paths=("/auth/csrf",),
            allow_bearer_without_cookies=True,
        )
        app = FastAPI()
        app.add_middleware(CSRFMiddleware, protector=protector)

        @app.get("/auth/csrf")
        def get_csrf(response: Response) -> dict[str, str]:
            token = generate_csrf_token(ephemeral_jwt_secret)
            set_csrf_cookie(response, token, secure=False, samesite="lax")
            return {"csrf_token": token}

        @app.post("/bots/mutate")
        def mutate() -> dict[str, str]:
            return {"status": "mutated"}

        client = TestClient(app)
        csrf_resp = client.get("/auth/csrf")
        assert csrf_resp.status_code == 200
        token = csrf_resp.json()["csrf_token"]

        # Mutating request without header fails 403
        assert client.post("/bots/mutate").status_code == 403
        # Mismatched header fails 403
        assert client.post("/bots/mutate", headers={DEFAULT_CSRF_HEADER: "forged.token"}).status_code == 403
        # Valid double-submit cookie + header succeeds
        assert client.post("/bots/mutate", headers={DEFAULT_CSRF_HEADER: token}).status_code == 200

        # Tampered cookie+header pair fails HMAC check 403
        tamper_client = TestClient(app)
        bad_pair = "tamperednonce12345678.invalidsignature"
        tamper_client.cookies.set(DEFAULT_CSRF_COOKIE, bad_pair)
        assert (
            tamper_client.post(
                "/bots/mutate",
                headers={DEFAULT_CSRF_HEADER: bad_pair},
            ).status_code
            == 403
        )

        # Non-browser pure Bearer client without cookies succeeds
        bare_client = TestClient(app)
        assert (
            bare_client.post("/bots/mutate", headers={"Authorization": "Bearer test-bearer-jwt"}).status_code
            == 200
        )


class TestSlidingWindowRateLimiter:
    def test_sliding_window_and_fastapi_429(self) -> None:
        now = 100.0
        limiter = InMemorySlidingWindowRateLimiter(clock=lambda: now)
        rule = RateLimitRule(requests=2, window_seconds=10, scope="login")

        assert limiter.check("1.2.3.4", rule).allowed is True
        assert limiter.check("1.2.3.4", rule).remaining == 0
        blocked = limiter.check("1.2.3.4", rule)
        assert blocked.allowed is False
        assert blocked.retry_after_seconds == 10

        # Advance time past sliding window
        now = 111.0
        assert limiter.check("1.2.3.4", rule).allowed is True

        # Verify FastAPI middleware & dependency 429 headers
        mw_limiter = InMemorySlidingWindowRateLimiter()
        app = FastAPI()
        app.add_middleware(
            RateLimitMiddleware,
            limiter=mw_limiter,
            route_rules=[("/auth/login", RateLimitRule(requests=2, window_seconds=60, scope="auth"))],
        )

        @app.post("/auth/login")
        def login() -> dict[str, bool]:
            return {"ok": True}

        dep_rule = RateLimitRule(requests=1, window_seconds=60, scope="upload")

        @app.post("/upload", dependencies=[Depends(rate_limit_dependency(mw_limiter, dep_rule))])
        def upload() -> dict[str, bool]:
            return {"uploaded": True}

        client = TestClient(app)
        assert client.post("/auth/login").status_code == 200
        assert client.post("/auth/login").status_code == 200
        limited = client.post("/auth/login")
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) >= 1

        assert client.post("/upload").status_code == 200
        assert client.post("/upload").status_code == 429


class TestAuditHashChain:
    def test_hash_chained_audit_log_and_tamper_detection(self, tmp_path: Path) -> None:
        log_file = tmp_path / "audit.jsonl"
        chain = AuditChain(log_path=log_file)
        e1 = chain.append(actor="alice", actor_role="admin", action="bot.create", resource_type="bot", resource_id="b1")
        e2 = chain.append(actor="alice", actor_role="admin", action="bot.start", resource_type="bot", resource_id="b1")
        e3 = chain.append(actor="bob", actor_role="operator", action="env.update", resource_type="bot", resource_id="b1")

        assert e2.prev_hash == e1.event_hash
        assert e3.prev_hash == e2.event_hash
        assert chain.verify().valid is True

        # Reload from append-only JSONL file
        reloaded = AuditChain(log_path=log_file)
        assert reloaded.verify().checked_count == 3

        # Tampering an event field breaks verification
        tampered = chain.events()
        tampered[1] = tampered[1].model_copy(update={"action": "bot.delete"})
        res = AuditChain.verify_chain(tampered)
        assert res.valid is False
        assert res.broken_seq == 2

        # Deleting a middle record breaks linkage
        gap_check = AuditChain.verify_chain([e1, e3])
        assert gap_check.valid is False
        assert gap_check.broken_seq == 3
