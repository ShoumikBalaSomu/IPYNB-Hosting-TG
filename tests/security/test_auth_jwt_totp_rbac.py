"""Security tests for Argon2id passwords, JWT auth, token revocation, RBAC, and TOTP 2FA."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import Depends, FastAPI, Response
from fastapi.testclient import TestClient
import jwt
import pyotp
import pytest

from backend.app.security import (
    DEFAULT_ACCESS_COOKIE,
    DEFAULT_REFRESH_COOKIE,
    InMemoryTokenBlocklist,
    JWTManager,
    Role,
    TokenClaims,
    TokenError,
    TokenRevokedError,
    clear_auth_cookies,
    generate_backup_codes,
    generate_totp_qr_svg,
    generate_totp_secret,
    get_provisioning_uri,
    hash_backup_codes,
    hash_password,
    needs_rehash,
    role_allows,
    set_auth_cookies,
    validate_password_strength,
    verify_backup_code,
    verify_password,
    verify_totp_code,
)


class TestArgon2idPasswordSecurity:
    def test_hash_and_verify_argon2id(self) -> None:
        pw = "CorrectHorseBattery99!"
        h1 = hash_password(pw)
        h2 = hash_password(pw)

        assert h1.startswith("$argon2id$")
        assert h2.startswith("$argon2id$")
        assert h1 != h2  # unique random salts
        assert verify_password(pw, h1) is True
        assert verify_password("WrongPassword!", h1) is False
        assert verify_password("", h1) is False
        assert verify_password(pw, "not-a-valid-phc-hash") is False
        assert verify_password(pw, "$2b$12$nonargonhashvalue") is False
        assert needs_rehash(h1) is False
        assert needs_rehash("$argon2i$v=19$m=16,t=2,p=1$abc$def") is True

    def test_password_strength_policy(self) -> None:
        with pytest.raises(ValueError):
            validate_password_strength("short", min_length=8)
        with pytest.raises(ValueError):
            validate_password_strength("lowercaseonly1", min_length=8, require_complexity=True)
        with pytest.raises(ValueError):
            validate_password_strength("bad\x00pass123", min_length=8)
        validate_password_strength("ValidPass123", min_length=8, require_complexity=True)


class TestJWTAndRBAC:
    def test_short_lived_jwt_roundtrip_and_tamper_rejection(self, ephemeral_jwt_secret: str) -> None:
        mgr = JWTManager(ephemeral_jwt_secret, access_ttl_seconds=300)
        token = mgr.create_access_token("user-1", Role.OPERATOR, username="alice", totp_verified=True)
        claims = mgr.verify_token(token, expected_type="access")

        assert claims.sub == "user-1"
        assert claims.role == Role.OPERATOR
        assert claims.username == "alice"
        assert claims.totp_verified is True
        assert claims.exp - claims.iat == 300

        # Reject wrong secret
        other_mgr = JWTManager(ephemeral_jwt_secret + "-different")
        with pytest.raises(TokenError):
            other_mgr.verify_token(token)

        # Reject alg=none forgery
        unsigned = jwt.encode(
            {
                "sub": "user-1",
                "role": "admin",
                "jti": "forged",
                "token_type": "access",
                "iat": int(datetime.now(UTC).timestamp()),
                "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
                "iss": mgr.issuer,
                "aud": mgr.audience,
            },
            key=None,
            algorithm="none",
        )
        with pytest.raises(TokenError):
            mgr.verify_token(unsigned)

    def test_refresh_token_cannot_be_used_as_access_token(self, ephemeral_jwt_secret: str) -> None:
        mgr = JWTManager(ephemeral_jwt_secret)
        refresh = mgr.create_refresh_token("user-2", Role.ADMIN)
        with pytest.raises(TokenError):
            mgr.verify_token(refresh, expected_type="access")
        claims = mgr.verify_token(refresh, expected_type="refresh")
        assert claims.token_type == "refresh"

    def test_expired_token_and_revocation_blocklist(self, ephemeral_jwt_secret: str) -> None:
        blocklist = InMemoryTokenBlocklist()
        mgr = JWTManager(ephemeral_jwt_secret, blocklist=blocklist)

        # Explicitly forged expired token
        past = int((datetime.now(UTC) - timedelta(seconds=60)).timestamp())
        expired_tok = jwt.encode(
            {
                "sub": "u1",
                "role": "viewer",
                "jti": "expired-jti",
                "token_type": "access",
                "iat": past - 120,
                "nbf": past - 120,
                "exp": past,
                "iss": mgr.issuer,
                "aud": mgr.audience,
            },
            ephemeral_jwt_secret,
            algorithm="HS256",
        )
        with pytest.raises(TokenError):
            mgr.verify_token(expired_tok)

        active = mgr.create_access_token("u1", Role.VIEWER)
        jti = mgr.revoke_token(active)
        assert blocklist.is_revoked(jti) is True
        with pytest.raises(TokenRevokedError):
            mgr.verify_token(active)

    def test_rbac_role_checks_and_fastapi_cookies(self, ephemeral_jwt_secret: str) -> None:
        assert role_allows(Role.ADMIN, [Role.ADMIN]) is True
        assert role_allows(Role.VIEWER, [Role.ADMIN, Role.OPERATOR]) is False
        assert role_allows(Role.ADMIN, [Role.VIEWER], hierarchical=True) is True

        mgr = JWTManager(ephemeral_jwt_secret)
        app = FastAPI()

        @app.post("/session")
        def issue_session(response: Response, role: str = "viewer") -> dict[str, str]:
            access = mgr.create_access_token("u-100", role, username="tester")
            refresh = mgr.create_refresh_token("u-100", role, username="tester")
            set_auth_cookies(response, access, refresh, secure=False, samesite="lax")
            return {"access_token": access}

        @app.post("/logout")
        def clear_session(response: Response) -> dict[str, str]:
            clear_auth_cookies(response, secure=False, samesite="lax")
            return {"status": "cleared"}

        @app.get("/viewer-area")
        def viewer_area(claims: TokenClaims = Depends(mgr.require_min_role(Role.VIEWER))) -> dict[str, str]:
            return {"role": claims.role.value}

        @app.get("/operator-area")
        def operator_area(
            claims: TokenClaims = Depends(mgr.require_roles(Role.OPERATOR, Role.ADMIN))
        ) -> dict[str, str]:
            return {"role": claims.role.value}

        @app.get("/admin-area")
        def admin_area(claims: TokenClaims = Depends(mgr.require_roles(Role.ADMIN))) -> dict[str, str]:
            return {"role": claims.role.value}

        client = TestClient(app)
        assert client.get("/viewer-area").status_code == 401

        # Viewer cookie session
        login_resp = client.post("/session?role=viewer")
        assert login_resp.status_code == 200
        set_cookie_headers = login_resp.headers.get_list("set-cookie")
        assert any(DEFAULT_ACCESS_COOKIE in c and "HttpOnly" in c and "SameSite=lax" in c for c in set_cookie_headers)
        assert any(DEFAULT_REFRESH_COOKIE in c and "HttpOnly" in c for c in set_cookie_headers)

        assert client.get("/viewer-area").status_code == 200
        assert client.get("/operator-area").status_code == 403
        assert client.get("/admin-area").status_code == 403

        # Operator via Bearer header overrides cookie
        op_token = mgr.create_access_token("u-op", Role.OPERATOR)
        assert client.get("/operator-area", headers={"Authorization": f"Bearer {op_token}"}).status_code == 200
        assert client.get("/admin-area", headers={"Authorization": f"Bearer {op_token}"}).status_code == 403

        # Admin via Bearer header
        admin_token = mgr.create_access_token("u-adm", Role.ADMIN)
        assert client.get("/admin-area", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200

        # Logout clears cookies
        logout_resp = client.post("/logout")
        assert logout_resp.status_code == 200
        assert client.get("/viewer-area").status_code == 401


class TestTOTPAndBackupCodes:
    def test_totp_provisioning_verification_and_replay_protection(self) -> None:
        secret = generate_totp_secret()
        uri = get_provisioning_uri(secret, "admin@example.com", issuer="IPYNB-Hosting-Server")
        assert uri.startswith("otpauth://totp/")
        assert "IPYNB-Hosting-Server" in uri

        svg = generate_totp_qr_svg(uri)
        assert "<svg" in svg

        fixed_dt = datetime(2026, 6, 1, 12, 0, 15, tzinfo=UTC)
        totp = pyotp.TOTP(secret)
        code = totp.at(fixed_dt)

        res1 = verify_totp_code(secret, code, at_time=fixed_dt)
        assert res1.valid is True
        assert res1.timestep is not None

        # Replaying exact same code within same timestep must be blocked
        replay = verify_totp_code(secret, code, last_used_timestep=res1.timestep, at_time=fixed_dt)
        assert replay.valid is False
        assert "already used" in (replay.reason or "").lower()

        # Wrong / malformed code rejected
        assert verify_totp_code(secret, "000000" if code != "000000" else "999999", at_time=fixed_dt).valid is False
        assert verify_totp_code(secret, "abcdef", at_time=fixed_dt).valid is False

    def test_single_use_backup_codes(self) -> None:
        codes = generate_backup_codes(count=4)
        assert len(codes) == 4
        hashed = hash_backup_codes(codes)
        assert all(h.startswith("$argon2id$") for h in hashed)

        # Verify valid code (even lowercase without hyphen)
        target = codes[1].replace("-", "").lower()
        ok = verify_backup_code(target, hashed)
        assert ok.valid is True
        assert ok.matched_index == 1
        assert len(ok.remaining_hashes) == 3

        # Single-use: re-using consumed code against remaining_hashes must fail
        reused = verify_backup_code(codes[1], ok.remaining_hashes)
        assert reused.valid is False
