"""Tests for FastAPI static SPA hosting mode, traversal guards, and embed-origin CSP headers."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.security import DEFAULT_CSP, build_security_headers_config, parse_embed_origins
from backend_test_helpers import make_test_settings


def _create_static_fixture(root: Path) -> Path:
    static_dir = root / "frontend_dist"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text(
        "<!doctype html><html><body><div id='root'>SPA_INDEX</div></body></html>",
        encoding="utf-8",
    )
    (static_dir / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    (assets_dir / "test.js").write_text("console.log('spa-asset-ok');", encoding="utf-8")
    (static_dir / ".env").write_text("JWT_SECRET=test-fixture-never-served", encoding="utf-8")
    (root / "secret.txt").write_text("OUTSIDE_STATIC_ROOT_SECRET", encoding="utf-8")
    return static_dir


def test_static_spa_routes_assets_and_traversal_protection(tmp_path: Path) -> None:
    static_dir = _create_static_fixture(tmp_path)
    symlink_path = static_dir / "assets" / "escape.txt"
    symlink_path.symlink_to(tmp_path / "secret.txt")

    settings = make_test_settings(tmp_path, serve_static_dir=static_dir)
    app = create_app(settings)

    with TestClient(app) as client:
        # /health and /api/health return 200 JSON
        health = client.get("/health")
        assert health.status_code == 200
        assert health.headers["content-type"].startswith("application/json")
        assert health.json()["status"] == "ok"
        assert health.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in health.headers["content-security-policy"]

        api_health = client.get("/api/health")
        assert api_health.status_code == 200
        assert api_health.json()["status"] == "ok"

        # Reserved /api and /ws paths return real 404 JSON (never HTML)
        missing_api = client.get("/api/nonexistent")
        assert missing_api.status_code == 404
        assert missing_api.headers["content-type"].startswith("application/json")
        assert "SPA_INDEX" not in missing_api.text

        missing_api_post = client.post(
            "/api/nonexistent",
            headers={"Authorization": "Bearer machine-probe"},
        )
        assert missing_api_post.status_code == 404
        assert missing_api_post.headers["content-type"].startswith("application/json")

        missing_ws = client.get("/ws/nonexistent")
        assert missing_ws.status_code == 404
        assert missing_ws.headers["content-type"].startswith("application/json")

        # SPA root & deep client links return index.html with strict headers
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "SPA_INDEX" in root_resp.text
        assert root_resp.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in root_resp.headers["content-security-policy"]

        deep_resp = client.get("/bots/bot-123/console")
        assert deep_resp.status_code == 200
        assert "SPA_INDEX" in deep_resp.text

        # Static asset files served directly
        asset_resp = client.get("/assets/test.js")
        assert asset_resp.status_code == 200
        assert "spa-asset-ok" in asset_resp.text
        assert asset_resp.headers["x-frame-options"] == "DENY"

        favicon_resp = client.get("/favicon.svg")
        assert favicon_resp.status_code == 200
        assert "<svg" in favicon_resp.text

        # Missing assets return 404 JSON rather than index.html
        missing_asset = client.get("/assets/missing.js")
        assert missing_asset.status_code == 404
        assert "SPA_INDEX" not in missing_asset.text

        # Path traversal, symlink escape, backslash, and dotfile probes return 404
        for probe in (
            "/%2e%2e/%2e%2e/etc/passwd",
            "/%2e%2e/secret.txt",
            "/assets/%2e%2e/secret.txt",
            "/assets/%2e%2e/%2e%2e/secret.txt",
            "/assets/escape.txt",
            "/assets%5csecret.txt",
            "/.env",
        ):
            resp = client.get(probe)
            assert resp.status_code == 404, f"Expected 404 for {probe}, got {resp.status_code}"
            assert "OUTSIDE_STATIC_ROOT_SECRET" not in resp.text
            assert "test-fixture-never-served" not in resp.text
            assert "SPA_INDEX" not in resp.text


def test_allow_embed_origins_updates_csp_and_omits_x_frame_options(tmp_path: Path) -> None:
    static_dir = _create_static_fixture(tmp_path)
    settings = make_test_settings(
        tmp_path,
        serve_static_dir=static_dir,
        allow_embed_origins="https://huggingface.co",
    )
    app = create_app(settings)

    with TestClient(app) as client:
        for path in ("/", "/assets/test.js", "/health"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert "x-frame-options" not in resp.headers
            csp = resp.headers["content-security-policy"]
            assert "frame-ancestors 'self' https://huggingface.co" in csp
            assert "frame-ancestors 'none'" not in csp


def test_embed_origins_validation_and_empty_static_dir_handling(tmp_path: Path) -> None:
    # Default config keeps strict DENY and DEFAULT_CSP
    default_cfg = build_security_headers_config()
    assert default_cfg.csp == DEFAULT_CSP
    assert default_cfg.x_frame_options == "DENY"

    # Multiple valid origins normalized & deduplicated
    assert parse_embed_origins("https://huggingface.co/ https://hf.co https://huggingface.co") == [
        "https://huggingface.co",
        "https://hf.co",
    ]

    # Invalid embed origins rejected
    for bad in (
        "*",
        "https://*.hf.space",
        "javascript:alert(1)",
        "https://huggingface.co; script-src 'unsafe-inline'",
        "https://user:pass@huggingface.co",
        "https://huggingface.co/spaces/foo",
        "ftp://huggingface.co",
    ):
        with pytest.raises(ValueError):
            parse_embed_origins(bad)
        with pytest.raises(ValueError):
            make_test_settings(tmp_path, allow_embed_origins=bad)

    # Empty SERVE_STATIC_DIR string resolves cleanly to None (never CWD '.')
    empty_static_settings = Settings(app_env="test", serve_static_dir="")  # type: ignore[arg-type]
    assert empty_static_settings.serve_static_dir is None

    # Directory without index.html does not mount SPA fallback or crash API routes
    empty_dir = tmp_path / "empty_static"
    empty_dir.mkdir()
    no_index_settings = make_test_settings(tmp_path, serve_static_dir=empty_dir)
    with TestClient(create_app(no_index_settings)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/").status_code == 404
