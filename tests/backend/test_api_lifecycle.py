"""Tests for auth, Argon2id, TOTP 2FA, RBAC, CSRF, SSRF, AES vault rotation, versions, and audit."""

from __future__ import annotations

import pyotp
from fastapi.testclient import TestClient

from backend_test_helpers import FIXTURES_DIR, build_ipynb_bytes, register_and_login_admin


def test_auth_csrf_rbac_totp_and_logout_revocation(client: TestClient) -> None:
    # 1. Bootstrap status starts False
    bs = client.get("/api/auth/bootstrap-status")
    assert bs.status_code == 200
    assert bs.json() == {"has_users": False}

    # 2. First user becomes admin
    admin_hdrs, admin_id = register_and_login_admin(client)
    assert admin_id

    # Verify security headers present
    assert client.get("/health").headers.get("x-content-type-options") == "nosniff"
    assert client.get("/health").headers.get("x-frame-options") == "DENY"

    # 3. Setup & enable TOTP 2FA
    setup_resp = client.post("/api/auth/totp/setup", headers=admin_hdrs)
    assert setup_resp.status_code == 200, setup_resp.text
    totp_secret = setup_resp.json()["secret"]
    assert setup_resp.json()["provisioning_uri"].startswith("otpauth://")

    code = pyotp.TOTP(totp_secret).now()
    verify_resp = client.post("/api/auth/totp/verify", json={"code": code}, headers=admin_hdrs)
    assert verify_resp.status_code == 200, verify_resp.text
    assert verify_resp.json()["enabled"] is True
    backup_codes = verify_resp.json()["backup_codes"]
    assert len(backup_codes) == 8

    # 4. Logout revokes JWT immediately
    logout_resp = client.post("/api/auth/logout", headers=admin_hdrs)
    assert logout_resp.status_code == 200
    assert client.get("/api/auth/me").status_code == 401

    # 5. Login with TOTP enabled requires totp_code and returns plain-English explanation
    no_totp = client.post(
        "/api/auth/login",
        json={"username": "admin_ops", "password": "Sup3rStr0ngTestPass!"},
    )
    assert no_totp.status_code == 401
    assert no_totp.json()["code"] == "totp_required"
    assert "Two-factor authentication" in no_totp.json()["explanation"]

    # Login succeeds with backup recovery code
    ok_login = client.post(
        "/api/auth/login",
        json={
            "username": "admin_ops",
            "password": "Sup3rStr0ngTestPass!",
            "totp_code": backup_codes[0],
        },
    )
    assert ok_login.status_code == 200, ok_login.text
    admin_hdrs = {"X-CSRF-Token": ok_login.json()["csrf_token"]}

    # 6. CSRF enforcement blocks mutating request without X-CSRF-Token when cookie is set
    no_csrf = client.post("/api/webhooks", json={})
    assert no_csrf.status_code == 403

    # 7. Second user gets viewer role; verify RBAC blocks viewer mutations & operator blocks admin
    viewer_reg = client.post(
        "/api/auth/register",
        json={"username": "viewer_user", "password": "ViewerPass123!"},
    )
    assert viewer_reg.status_code == 201
    assert viewer_reg.json()["user"]["role"] == "viewer"
    viewer_id = viewer_reg.json()["user"]["id"]
    viewer_hdrs = {"X-CSRF-Token": viewer_reg.json()["csrf_token"]}

    # Viewer cannot upload a bot (403)
    hb_bytes = (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes()
    forbidden_upload = client.post(
        "/api/bots/upload",
        files={"file": ("heartbeat_bot.ipynb", hb_bytes, "application/json")},
        data={"name": "viewer-blocked"},
        headers=viewer_hdrs,
    )
    assert forbidden_upload.status_code == 403
    assert "explanation" in forbidden_upload.json()

    # Re-login as admin and promote viewer_user -> operator
    client.post(
        "/api/auth/login",
        json={
            "username": "admin_ops",
            "password": "Sup3rStr0ngTestPass!",
            "totp_code": backup_codes[1],
        },
    )
    # Fetch fresh csrf after login
    me_resp = client.get("/api/auth/me")
    admin_hdrs = {"X-CSRF-Token": me_resp.json()["csrf_token"]}
    promote = client.patch(
        f"/api/auth/users/{viewer_id}/role",
        json={"role": "operator"},
        headers=admin_hdrs,
    )
    assert promote.status_code == 200
    assert promote.json()["role"] == "operator"

    # Log in as operator and verify operator cannot rotate master key (403)
    op_login = client.post(
        "/api/auth/login",
        json={"username": "viewer_user", "password": "ViewerPass123!"},
    )
    assert op_login.status_code == 200
    op_hdrs = {"X-CSRF-Token": op_login.json()["csrf_token"]}
    rot_forbidden = client.post(
        "/api/audit/rotate-master-key",
        json={"new_master_key": "a" * 40, "confirm_phrase": "ROTATE"},
        headers=op_hdrs,
    )
    assert rot_forbidden.status_code == 403


def test_notebook_upload_ast_versions_ssrf_env_vault_rotation_and_audit(client: TestClient) -> None:
    admin_hdrs, _ = register_and_login_admin(client)

    # 1. Path traversal filename blocked
    hb_bytes = (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes()
    bad_name = client.post(
        "/api/bots/upload",
        files={"file": ("../../etc/passwd.ipynb", hb_bytes, "application/json")},
        data={"name": "bad-path"},
        headers=admin_hdrs,
    )
    assert bad_name.status_code == 400
    assert "explanation" in bad_name.json()

    # 2. SSRF blocks metadata IP on Git import and webhook creation
    ssrf_git = client.post(
        "/api/bots/import-git",
        json={"name": "ssrf-bot", "git_url": "https://169.254.169.254/latest/meta-data.ipynb"},
        headers=admin_hdrs,
    )
    assert ssrf_git.status_code == 400
    assert ssrf_git.json()["code"] == "git_import_failed"

    ssrf_wh = client.post(
        "/api/webhooks",
        json={"name": "bad-wh", "provider": "http", "url": "https://127.0.0.1/hook"},
        headers=admin_hdrs,
    )
    assert ssrf_wh.status_code == 400
    assert ssrf_wh.json()["code"] == "ssrf_blocked"

    # 3. Upload v1 (risky AST pattern emits non-blocking AST findings!)
    risky_nb = build_ipynb_bytes(
        ["import os\nos.system('echo hi')\nprint('ok')"], markdown="# Risky Bot"
    )
    up1 = client.post(
        "/api/bots/upload",
        files={"file": ("risky_v1.ipynb", risky_nb, "application/json")},
        data={"name": "versioned-bot", "description": "Testing versions"},
        headers=admin_hdrs,
    )
    assert up1.status_code == 201, up1.text
    bot_data = up1.json()
    bot_id = bot_data["id"]
    v1_id = bot_data["active_version_id"]
    assert bot_data["ast_warning_count"] >= 1
    assert bot_data["ast_risk_level"] in {"high", "critical", "medium"}

    # 4. Upload v2 (clean heartbeat notebook) and inspect cells + versions
    up2 = client.post(
        f"/api/bots/{bot_id}/versions",
        files={"file": ("heartbeat_v2.ipynb", hb_bytes, "application/json")},
        data={"commit_message": "Clean heartbeat v2"},
        headers=admin_hdrs,
    )
    assert up2.status_code == 201, up2.text
    v2_id = up2.json()["id"]
    assert up2.json()["version_number"] == 2

    versions = client.get(f"/api/bots/{bot_id}/versions").json()
    assert len(versions) == 2

    v2_detail = client.get(f"/api/bots/{bot_id}/versions/{v2_id}").json()
    assert len(v2_detail["cells"]) == 4
    assert v2_detail["cells"][0]["cell_type"] == "markdown"

    # 5. Rollback to v1
    rb = client.post(f"/api/bots/{bot_id}/versions/{v1_id}/rollback", headers=admin_hdrs)
    assert rb.status_code == 200
    assert client.get(f"/api/bots/{bot_id}").json()["active_version_id"] == v1_id

    # 6. Encrypted env vars (masked in list, explicit reveal works, survives master key rotation)
    secret_val = "sk_test_example_9988776655"
    put_env = client.put(
        f"/api/bots/{bot_id}/env",
        json={"key": "BOT_TOKEN", "value": secret_val},
        headers=admin_hdrs,
    )
    assert put_env.status_code == 200
    assert secret_val not in put_env.text

    listed_env = client.get(f"/api/bots/{bot_id}/env").json()
    assert len(listed_env) == 1
    assert listed_env[0]["masked_value"] != secret_val
    assert listed_env[0]["masked_value"].endswith("6655")

    revealed = client.post(f"/api/bots/{bot_id}/env/BOT_TOKEN/reveal", headers=admin_hdrs)
    assert revealed.status_code == 200
    assert revealed.json()["value"] == secret_val

    # Rotate master key
    rot = client.post(
        "/api/audit/rotate-master-key",
        json={"new_master_key": "rotated-master-key-with-plenty-of-entropy-1234", "confirm_phrase": "ROTATE"},
        headers=admin_hdrs,
    )
    assert rot.status_code == 200, rot.text
    assert rot.json()["rotated_env_vars"] == 1
    assert rot.json()["new_key_version"] == 2

    revealed_after = client.post(f"/api/bots/{bot_id}/env/BOT_TOKEN/reveal", headers=admin_hdrs)
    assert revealed_after.status_code == 200
    assert revealed_after.json()["value"] == secret_val

    # 7. Audit chain verification passes cleanly
    verify_audit = client.get("/api/audit/verify").json()
    assert verify_audit["valid"] is True
    assert verify_audit["total_entries"] >= 5


def test_settings_cors_origins_env_parsing(monkeypatch) -> None:
    from backend.app.config import Settings

    monkeypatch.setenv("CORS_ORIGINS", "http://127.0.0.1:8000,http://localhost:5173")
    s1 = Settings()
    assert s1.cors_origins == ["http://127.0.0.1:8000", "http://localhost:5173"]

    monkeypatch.setenv("CORS_ORIGINS", '["https://app.example.com"]')
    s2 = Settings()
    assert s2.cors_origins == ["https://app.example.com"]

    monkeypatch.setenv("CORS_ORIGINS", "")
    s3 = Settings()
    assert s3.cors_origins == []


def test_non_failing_session_endpoint_and_utc_z_timestamps(client: TestClient) -> None:
    # Unauthenticated boot must return HTTP 200 with authenticated=False (0 console errors)
    anon = client.get("/api/auth/session")
    assert anon.status_code == 200, anon.text
    assert anon.json() == {"authenticated": False, "has_users": False, "session": None}

    # Register user -> session returns authenticated=True, has_users=True, and Z-suffixed timestamps
    hdrs, _ = register_and_login_admin(client)
    authed = client.get("/api/auth/session")
    assert authed.status_code == 200, authed.text
    body = authed.json()
    assert body["authenticated"] is True
    assert body["has_users"] is True
    assert body["session"]["user"]["created_at"].endswith("Z")
    assert body["session"]["user"]["last_login_at"].endswith("Z")

    # Overview timestamps also serialize with explicit UTC 'Z' suffix
    ov = client.get("/api/monitoring/overview").json()
    assert ov["server_time"].endswith("Z")
    assert ov["nodes"][0]["last_heartbeat_at"].endswith("Z")
    assert hdrs["X-CSRF-Token"] == body["session"]["csrf_token"]


def test_bot_access_policy_and_telegram_105_endpoints(
    client: TestClient, monkeypatch
) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["version"] == "2.0.1"

    hdrs, _ = register_and_login_admin(client)
    up = client.post(
        "/api/bots/upload",
        files={"file": ("hb.ipynb", (FIXTURES_DIR / "heartbeat_bot.ipynb").read_bytes(), "application/json")},
        data={"name": "tg-access-bot"},
        headers=hdrs,
    )
    assert up.status_code == 201, up.text
    bot_id = up.json()["id"]
    assert up.json()["access_mode"] == "everyone"

    # Empty allowlist rejected on allowlist / owner_only modes
    bad = client.put(
        f"/api/bots/{bot_id}/access",
        json={"access_mode": "allowlist", "allowed_users": [], "blocked_users": []},
        headers=hdrs,
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "access_allowlist_empty"

    # Normalized principals persisted cleanly
    ok = client.put(
        f"/api/bots/{bot_id}/access",
        json={
            "access_mode": "allowlist",
            "allowed_users": ["1001", "@Alice"],
            "blocked_users": ["@Spammer"],
            "access_denied_message": "Members only.",
        },
        headers=hdrs,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["access_mode"] == "allowlist"
    assert ok.json()["allowed_users"] == ["1001", "@alice"]
    assert ok.json()["blocked_users"] == ["@spammer"]
    assert ok.json()["access_denied_message"] == "Members only."

    # Telegram info without vaulted token returns configured=False; settings PUT rejects cleanly
    info_unconf = client.get(f"/api/bots/{bot_id}/telegram/info")
    assert info_unconf.status_code == 200
    assert info_unconf.json()["configured"] is False

    settings_missing = client.put(
        f"/api/bots/{bot_id}/telegram/settings",
        json={"has_topics_enabled": True},
        headers=hdrs,
    )
    assert settings_missing.status_code == 400
    assert settings_missing.json()["code"] == "telegram_token_missing"

    # Store vaulted placeholder token & stub TelegramBotAPI105Client calls (no network egress)
    client.put(
        f"/api/bots/{bot_id}/env",
        json={"key": "TELEGRAM_BOT_TOKEN", "value": "123456:TEST_SYNTHETIC_PLACEHOLDER"},
        headers=hdrs,
    )

    from worker.telegram_sdk import TelegramBotAPI105Client

    captured_calls: list[dict] = []

    async def fake_get_me(self) -> dict:
        return {
            "id": 123456,
            "first_name": "DemoBot",
            "username": "demo_105_bot",
            "active_usernames": ["demo_105_bot"],
            "can_join_groups": True,
            "can_read_all_group_messages": False,
            "supports_inline_queries": True,
            "has_topics_enabled": True,
            "has_topic_sidebar": True,
        }

    async def fake_set_my_settings(self, **kwargs) -> bool:
        captured_calls.append(kwargs)
        return True

    monkeypatch.setattr(TelegramBotAPI105Client, "get_me", fake_get_me)
    monkeypatch.setattr(TelegramBotAPI105Client, "set_my_settings", fake_set_my_settings)

    info_conf = client.get(f"/api/bots/{bot_id}/telegram/info")
    assert info_conf.status_code == 200
    assert info_conf.json()["configured"] is True
    assert info_conf.json()["username"] == "demo_105_bot"
    assert info_conf.json()["has_topic_sidebar"] is True

    upd = client.put(
        f"/api/bots/{bot_id}/telegram/settings",
        json={
            "can_join_groups": True,
            "has_topics_enabled": True,
            "has_topic_sidebar": True,
            "callback_query_mode": "inline",
        },
        headers=hdrs,
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["configured"] is True
    assert captured_calls[0]["callback_query_mode"] == "inline"
