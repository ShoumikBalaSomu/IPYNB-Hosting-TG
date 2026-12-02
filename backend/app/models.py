"""Parameterized SQLAlchemy ORM models compatible with SQLite and Postgres."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    """Return timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC DateTime preserving tzinfo across SQLite and Postgres."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


def new_uuid() -> str:
    """Generate a UUID4 string primary key."""
    return str(uuid.uuid4())


BIGINT_PK = BigInteger().with_variant(Integer, "sqlite")


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="viewer", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    totp_backup_codes_hash: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow
    )
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class RevokedToken(Base):
    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    revoked_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class WorkerNode(Base):
    __tablename__ = "worker_nodes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    node_type: Mapped[str] = mapped_column(String(32), default="federated", nullable=False)
    region: Mapped[str] = mapped_column(String(64), default="local", nullable=False)
    provider: Mapped[str] = mapped_column(String(64), default="local", nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="Online", index=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    max_bots: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    active_bots: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cpu_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ram_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ram_used_mb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ram_total_mb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    disk_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    disk_read_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    disk_write_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    net_sent_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    net_recv_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), index=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    bots: Mapped[list["Bot"]] = relationship(back_populates="assigned_node")


class Bot(Base):
    __tablename__ = "bots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    owner_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    source_type: Mapped[str] = mapped_column(String(32), default="upload", nullable=False)
    git_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    git_branch: Mapped[str | None] = mapped_column(String(128), nullable=True)
    git_subpath: Mapped[str | None] = mapped_column(String(512), nullable=True)
    active_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    assigned_node_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("worker_nodes.id", ondelete="SET NULL"), index=True, nullable=True
    )
    preferred_node_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    # Lifecycle state
    status: Mapped[str] = mapped_column(String(32), default="Stopped", index=True)
    desired_state: Mapped[str] = mapped_column(String(32), default="stopped", nullable=False)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_explanation: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Restart & backoff policy
    restart_policy: Mapped[str] = mapped_column(String(32), default="on-failure", nullable=False)
    max_restarts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    restart_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    backoff_base_seconds: Mapped[float] = mapped_column(Float, default=2.0, nullable=False)
    backoff_max_seconds: Mapped[float] = mapped_column(Float, default=60.0, nullable=False)

    # Cell-range & schedule controls
    run_mode: Mapped[str] = mapped_column(String(32), default="full", nullable=False)
    start_cell: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_cell: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schedule_cron: Mapped[str | None] = mapped_column(String(128), nullable=True)
    schedule_interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    # Resource & timestamps
    last_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_stopped_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True
    )
    cpu_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ram_mb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ram_limit_mb: Mapped[int] = mapped_column(Integer, default=512, nullable=False)
    cpu_limit_percent: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    # Per-bot end-user access policy (Everyone vs. Allowlist vs. Owner Only)
    access_mode: Mapped[str] = mapped_column(String(32), default="everyone", nullable=False)
    allowed_users: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    blocked_users: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    access_denied_message: Mapped[str] = mapped_column(
        String(280),
        default="You do not have permission to use this bot.",
        nullable=False,
    )

    venv_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    venv_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow
    )

    assigned_node: Mapped[WorkerNode | None] = relationship(back_populates="bots")
    versions: Mapped[list["NotebookVersion"]] = relationship(
        back_populates="bot", cascade="all, delete-orphan"
    )
    env_vars: Mapped[list["BotEnvVar"]] = relationship(
        back_populates="bot", cascade="all, delete-orphan"
    )


class NotebookVersion(Base):
    __tablename__ = "notebook_versions"
    __table_args__ = (UniqueConstraint("bot_id", "version_number", name="uq_bot_version_num"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    bot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("bots.id", ondelete="CASCADE"), index=True, nullable=False
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    cell_count: Mapped[int] = mapped_column(Integer, nullable=False)
    cells_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    raw_ipynb_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    raw_ipynb_json: Mapped[str] = mapped_column(Text, nullable=False)
    detected_packages: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    ast_findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    ast_risk_level: Mapped[str] = mapped_column(String(32), default="none", nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    commit_message: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    bot: Mapped[Bot] = relationship(back_populates="versions")


class BotEnvVar(Base):
    __tablename__ = "bot_env_vars"
    __table_args__ = (UniqueConstraint("bot_id", "key", name="uq_bot_env_key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    bot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("bots.id", ondelete="CASCADE"), index=True, nullable=False
    )
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    encrypted_value: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    masked_preview: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow
    )

    bot: Mapped[Bot] = relationship(back_populates="env_vars")


class BotLog(Base):
    __tablename__ = "bot_logs"
    __table_args__ = (Index("ix_bot_logs_bot_created", "bot_id", "created_at"),)

    id: Mapped[int] = mapped_column(BIGINT_PK, primary_key=True, autoincrement=True)
    bot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("bots.id", ondelete="CASCADE"), index=True, nullable=False
    )
    run_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    stream: Mapped[str] = mapped_column(String(16), default="stdout", nullable=False)
    level: Mapped[str] = mapped_column(String(16), default="INFO", nullable=False)
    cell_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, index=True
    )


class MetricSample(Base):
    __tablename__ = "metric_samples"
    __table_args__ = (
        Index("ix_metric_samples_scope_target_time", "scope", "target_id", "recorded_at"),
    )

    id: Mapped[int] = mapped_column(BIGINT_PK, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    cpu_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ram_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ram_mb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    disk_read_bps: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    disk_write_bps: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    net_rx_bps: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    net_tx_bps: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, index=True
    )


class UptimeCheck(Base):
    __tablename__ = "uptime_checks"
    __table_args__ = (
        Index("ix_uptime_checks_target_time", "target_type", "target_id", "checked_at"),
    )

    id: Mapped[int] = mapped_column(BIGINT_PK, primary_key=True, autoincrement=True)
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    is_up: Mapped[bool] = mapped_column(Boolean, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, index=True
    )


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (Index("ix_incidents_target_started", "target_type", "target_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    target_name: Mapped[str] = mapped_column(String(128), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="warning", nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, default="", nullable=False)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    started_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, index=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class AlertRule(Base):
    __tablename__ = "alert_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    target_type: Mapped[str] = mapped_column(String(16), default="node", nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    metric: Mapped[str] = mapped_column(String(32), nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class WebhookTarget(Base):
    __tablename__ = "webhook_targets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), default="http", nullable=False)
    url_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    url_masked: Mapped[str] = mapped_column(String(512), nullable=False)
    secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    events: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_triggered_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BIGINT_PK, primary_key=True, autoincrement=True)
    seq: Mapped[int] = mapped_column(Integer, unique=True, index=True, nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_username: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), default="system", nullable=False)
    action: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    outcome: Mapped[str] = mapped_column(String(32), default="success", nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    timestamp_iso: Mapped[str] = mapped_column(String(64), nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, index=True
    )


class NodeJob(Base):
    __tablename__ = "node_jobs"
    __table_args__ = (Index("ix_node_jobs_node_status", "node_id", "status"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    bot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("bots.id", ondelete="CASCADE"), index=True, nullable=False
    )
    node_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("worker_nodes.id", ondelete="CASCADE"), index=True, nullable=False
    )
    version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    start_cell: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_cell: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow
    )
