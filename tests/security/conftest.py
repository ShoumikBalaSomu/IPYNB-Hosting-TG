"""Shared pytest fixtures for security control verification (ephemeral test secrets only)."""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture
def ephemeral_jwt_secret() -> str:
    """Generate a fresh per-test ephemeral HMAC secret (never hardcoded)."""
    return f"test-ephemeral-jwt-{secrets.token_urlsafe(32)}"


@pytest.fixture
def ephemeral_master_key() -> str:
    """Generate a fresh per-test ephemeral vault master key (never hardcoded)."""
    return f"test-ephemeral-master-{secrets.token_urlsafe(32)}"
