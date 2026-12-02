"""Reusable helpers for backend pytest suite (no package shadowing of `backend/`)."""

from __future__ import annotations

import json
import secrets
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "bots"


def make_test_settings(tmp_path: Path, **overrides: object) -> Settings:
    """Create isolated per-test Settings backed by a temp SQLite DB and temp workspaces."""
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "workspaces"
    data_dir.mkdir(parents=True, exist_ok=True)
    ws_dir.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, object] = {
        "app_env": "test",
        "database_url": f"sqlite+aiosqlite:///{data_dir / 'test.db'}",
        "jwt_secret": f"test-jwt-{secrets.token_urlsafe(32)}",
        "master_key": f"test-master-{secrets.token_urlsafe(32)}",
        "federation_token": f"test-fed-{secrets.token_urlsafe(24)}",
        "data_dir": data_dir,
        "workspaces_dir": ws_dir,
        "cookie_secure": False,
        "enable_hsts": False,
        "metrics_sample_interval_seconds": 1,
        "node_heartbeat_timeout_seconds": 5,
    }
    kwargs.update(overrides)
    return Settings(**kwargs)  # type: ignore[arg-type]


def register_and_login_admin(
    client: TestClient,
    username: str = "admin_ops",
    password: str = "Sup3rStr0ngTestPass!",
) -> tuple[dict[str, str], str]:
    """Register initial admin user and return (csrf_headers, user_id)."""
    resp = client.post(
        "/api/auth/register",
        json={"username": username, "password": password, "email": f"{username}@example.com"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return {"X-CSRF-Token": body["csrf_token"]}, body["user"]["id"]


def build_ipynb_bytes(code_cells: list[str], markdown: str | None = None) -> bytes:
    """Construct a valid nbformat v4.5 notebook payload in memory."""
    cells: list[dict[str, object]] = []
    if markdown:
        cells.append({"cell_type": "markdown", "metadata": {}, "source": [markdown]})
    for src in code_cells:
        cells.append(
            {
                "cell_type": "code",
                "execution_count": None,
                "metadata": {},
                "outputs": [],
                "source": [src],
            }
        )
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}
        },
        "cells": cells,
    }
    return json.dumps(nb).encode("utf-8")
