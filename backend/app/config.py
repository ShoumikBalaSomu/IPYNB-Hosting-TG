"""Application settings and runtime configuration."""

from __future__ import annotations

import json
import logging
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .security.headers import parse_embed_origins

logger = logging.getLogger(__name__)

# Process-stable ephemeral dev/test secrets so multiple Settings loads in the
# same process (e.g., tests or reload) verify tokens consistently without
# committing hardcoded secrets in source.
_EPHEMERAL_DEV_SECRETS: dict[str, str] = {}


def _get_ephemeral_secret(name: str, length: int = 48) -> str:
    if name not in _EPHEMERAL_DEV_SECRETS:
        _EPHEMERAL_DEV_SECRETS[name] = secrets.token_urlsafe(length)
    return _EPHEMERAL_DEV_SECRETS[name]


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_name: str = "IPYNB Hosting Server"
    host: str = "127.0.0.1"
    port: int = 8000

    # Database & cache
    database_url: str = "sqlite+aiosqlite:///./data/ipynb_host.db"
    redis_url: str = ""

    # Secrets
    jwt_secret: str = ""
    jwt_access_ttl_seconds: int = Field(default=1800, ge=60)
    jwt_refresh_ttl_seconds: int = Field(default=604800, ge=300)
    master_key: str = ""
    federation_token: str = ""
    totp_issuer: str = "IPYNB-Hosting-Server"

    # Security & HTTP
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    trust_proxy: bool = False
    enable_hsts: bool = False
    allow_embed_origins: str = ""
    serve_static_dir: Path | None = None

    # Execution & Sandbox
    runtime_engine: Literal["auto", "ast_runner", "jupyter_kernel"] = "auto"
    sandbox_mode: Literal["subprocess", "docker", "podman"] = "subprocess"
    sandbox_max_memory_mb: int = Field(default=512, ge=64)
    sandbox_max_cpu_seconds: int = Field(default=0, ge=0)
    sandbox_max_pids: int = Field(default=64, ge=8)
    sandbox_max_file_size_mb: int = Field(default=64, ge=4)
    sandbox_network_none: bool = False
    sandbox_image: str = "ipynb-sandbox-runner:latest"

    # Storage & Uploads
    data_dir: Path = Path("./data")
    workspaces_dir: Path = Path("./workspaces")
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)

    # Monitoring, Uptime & Webhooks
    metrics_sample_interval_seconds: int = Field(default=5, ge=1)
    metrics_retention_hours: int = Field(default=168, ge=1)
    heartbeat_interval_seconds: int = Field(default=5, ge=1)
    node_heartbeat_timeout_seconds: int = Field(default=30, ge=5)
    webhook_allow_http: bool = False
    webhook_timeout_seconds: int = Field(default=10, ge=1)

    # Optional initial bootstrap admin (explicitly configured via env)
    bootstrap_admin_username: str = ""
    bootstrap_admin_password: str = ""

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                parsed = json.loads(raw)
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in raw.split(",") if item.strip()]
        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        return ["http://localhost:5173", "http://127.0.0.1:5173"]

    @field_validator("serve_static_dir", mode="before")
    @classmethod
    def _parse_serve_static_dir(cls, value: Any) -> Path | None:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            return Path(stripped)
        if isinstance(value, Path):
            return value
        return Path(str(value))

    @model_validator(mode="after")
    def _validate_and_fill_secrets(self) -> "Settings":
        if self.app_env == "production":
            if len(self.jwt_secret.strip()) < 32:
                raise ValueError("JWT_SECRET must be set to at least 32 characters in production.")
            if len(self.master_key.strip()) < 32:
                raise ValueError("MASTER_KEY must be set to at least 32 characters in production.")
            if len(self.federation_token.strip()) < 24:
                raise ValueError(
                    "FEDERATION_TOKEN must be set to at least 24 characters in production."
                )
        else:
            if not self.jwt_secret.strip():
                self.jwt_secret = _get_ephemeral_secret("JWT_SECRET")
                logger.warning("JWT_SECRET not set; using ephemeral development secret.")
            if not self.master_key.strip():
                self.master_key = _get_ephemeral_secret("MASTER_KEY")
                logger.warning("MASTER_KEY not set; using ephemeral development vault key.")
            if not self.federation_token.strip():
                self.federation_token = _get_ephemeral_secret("FEDERATION_TOKEN", 32)
                logger.warning("FEDERATION_TOKEN not set; using ephemeral development token.")

        if self.cookie_samesite == "none" and not self.cookie_secure:
            raise ValueError("COOKIE_SAMESITE='none' requires COOKIE_SECURE=true.")

        if self.allow_embed_origins.strip():
            parse_embed_origins(self.allow_embed_origins)

        self.data_dir = Path(self.data_dir).resolve()
        self.workspaces_dir = Path(self.workspaces_dir).resolve()
        if self.serve_static_dir is not None:
            self.serve_static_dir = Path(self.serve_static_dir).expanduser().resolve()
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings."""
    return Settings()


def reset_settings_cache() -> Settings:
    """Clear settings cache (used in tests after env overrides) and return fresh settings."""
    get_settings.cache_clear()
    return get_settings()
