"""Shared pytest fixtures for backend API, supervisor, telemetry, and federation tests."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
for p in (str(REPO_ROOT), str(THIS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from backend.app.config import Settings  # noqa: E402
from backend.app.main import create_app  # noqa: E402
from backend_test_helpers import make_test_settings  # noqa: E402


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    return make_test_settings(tmp_path)


@pytest.fixture
def client(test_settings: Settings) -> Iterator[TestClient]:
    """Yield a TestClient with active FastAPI lifespan and clean teardown."""
    app = create_app(test_settings)
    with TestClient(app) as c:
        yield c
