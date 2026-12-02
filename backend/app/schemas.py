"""Pydantic v2 request/response schemas (no Ellipsis or RootModel per FastAPI guidelines)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer


def _serialize_utc_datetime(dt: UTCDatetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


UTCDatetime = Annotated[
    datetime, PlainSerializer(_serialize_utc_datetime, return_type=str, when_used="json")
]


class ErrorResponse(BaseModel):
    """Structured error response with plain-English explanation and optional traceback."""

    detail: str
    explanation: str
    traceback: str | None = None
    code: str = "error"


# ---------------------------------------------------------------------------
# Auth & Users
# ---------------------------------------------------------------------------


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)
    email: str | None = Field(default=None, max_length=255)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    totp_code: str | None = Field(default=None, max_length=16)


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    email: str | None = None
    role: str
    is_active: bool
    totp_enabled: bool
    created_at: UTCDatetime
    last_login_at: UTCDatetime | None = None


class AuthSessionResponse(BaseModel):
    user: UserSummary
    csrf_token: str
    expires_in: int
    requires_totp: bool = False


class SessionStatusResponse(BaseModel):
    authenticated: bool
    has_users: bool
    session: AuthSessionResponse | None = None


class TotpSetupResponse(BaseModel):
    secret: str
    provisioning_uri: str
    qr_svg_data_uri: str | None = None


class TotpVerifyRequest(BaseModel):
    code: str = Field(min_length=6, max_length=16)


class TotpEnableResponse(BaseModel):
    enabled: bool
    backup_codes: list[str] = Field(default_factory=list)


class UserRoleUpdateRequest(BaseModel):
    role: Literal["admin", "operator", "viewer"]


# ---------------------------------------------------------------------------
# Bots, Notebooks, Env Vars, Schedules, Logs
# ---------------------------------------------------------------------------


class UptimeSummary(BaseModel):
    uptime_24h: float
    uptime_7d: float
    uptime_30d: float
    total_checks: int


class BotResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    source_type: str
    git_url: str | None = None
    git_branch: str | None = None
    git_subpath: str | None = None
    active_version_id: str | None = None
    assigned_node_id: str | None = None
    preferred_node_id: str | None = None
    status: str
    desired_state: str
    pid: int | None = None
    last_exit_code: int | None = None
    last_error: str | None = None
    last_error_explanation: str | None = None
    restart_policy: str
    max_restarts: int
    restart_count: int
    backoff_base_seconds: float
    backoff_max_seconds: float
    run_mode: str
    start_cell: int | None = None
    end_cell: int | None = None
    schedule_cron: str | None = None
    schedule_interval_seconds: int | None = None
    schedule_enabled: bool
    next_run_at: UTCDatetime | None = None
    last_started_at: UTCDatetime | None = None
    last_stopped_at: UTCDatetime | None = None
    last_heartbeat_at: UTCDatetime | None = None
    cpu_percent: float
    ram_mb: float
    ram_limit_mb: int
    cpu_limit_percent: int
    access_mode: str = "everyone"
    allowed_users: list[str] = Field(default_factory=list)
    blocked_users: list[str] = Field(default_factory=list)
    access_denied_message: str = "You do not have permission to use this bot."
    venv_status: str
    created_at: UTCDatetime
    updated_at: UTCDatetime
    uptime: UptimeSummary | None = None
    ast_risk_level: str | None = None
    ast_warning_count: int = 0


class BotCreateGitRequest(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    description: str = Field(default="", max_length=1000)
    git_url: str = Field(min_length=8, max_length=1024)
    git_branch: str | None = Field(default=None, max_length=128)
    git_subpath: str | None = Field(default=None, max_length=512)
    preferred_node_id: str | None = None


class BotRunRequest(BaseModel):
    run_mode: Literal["full", "cell_range"] = "full"
    start_cell: int | None = Field(default=None, ge=0)
    end_cell: int | None = Field(default=None, ge=0)
    node_id: str | None = None


class BotPolicyUpdateRequest(BaseModel):
    restart_policy: Literal["always", "on-failure", "never"] | None = None
    max_restarts: int | None = Field(default=None, ge=0, le=100)
    backoff_base_seconds: float | None = Field(default=None, ge=0.2, le=300.0)
    backoff_max_seconds: float | None = Field(default=None, ge=1.0, le=3600.0)
    ram_limit_mb: int | None = Field(default=None, ge=64, le=32768)
    cpu_limit_percent: int | None = Field(default=None, ge=10, le=1600)
    preferred_node_id: str | None = None


class BotScheduleRequest(BaseModel):
    enabled: bool = True
    cron: str | None = Field(default=None, max_length=128)
    interval_seconds: int | None = Field(default=None, ge=5, le=86400 * 30)
    run_mode: Literal["full", "cell_range"] = "full"
    start_cell: int | None = Field(default=None, ge=0)
    end_cell: int | None = Field(default=None, ge=0)


class NotebookCellView(BaseModel):
    index: int
    cell_type: str
    source: str
    outputs_summary: list[str] = Field(default_factory=list)
    execution_count: int | None = None


class AstFindingView(BaseModel):
    severity: str
    rule_id: str
    message: str
    line: int | None = None
    cell_index: int | None = None
    snippet: str | None = None


class NotebookVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    bot_id: str
    version_number: int
    filename: str
    sha256: str
    size_bytes: int
    cell_count: int
    detected_packages: list[str]
    ast_findings: list[dict[str, Any]]
    ast_risk_level: str
    created_by: str | None = None
    commit_message: str
    created_at: UTCDatetime
    cells: list[NotebookCellView] | None = None


class EnvVarSetRequest(BaseModel):
    key: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    value: str = Field(max_length=16384)


class EnvVarResponse(BaseModel):
    id: str
    bot_id: str
    key: str
    masked_value: str
    key_version: int
    updated_at: UTCDatetime


class EnvVarRevealResponse(BaseModel):
    key: str
    value: str


class MasterKeyRotateRequest(BaseModel):
    new_master_key: str = Field(min_length=32, max_length=256)
    confirm_phrase: str = Field(min_length=1, max_length=64)


class MasterKeyRotateResponse(BaseModel):
    rotated_env_vars: int
    rotated_totp_secrets: int
    rotated_webhooks: int
    new_key_version: int


class BotLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    bot_id: str
    run_id: str | None = None
    stream: str
    level: str
    cell_index: int | None = None
    message: str
    created_at: UTCDatetime


# ---------------------------------------------------------------------------
# Monitoring, Nodes, Uptime, Incidents, Alert Rules, Webhooks, Audit
# ---------------------------------------------------------------------------


class NodeRegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    region: str = Field(default="local", max_length=64)
    provider: str = Field(default="local", max_length=64)
    base_url: str | None = Field(default=None, max_length=512)
    max_bots: int = Field(default=10, ge=1, le=1000)
    is_primary: bool = False
    capabilities: dict[str, Any] = Field(default_factory=dict)


class NodeHeartbeatRequest(BaseModel):
    cpu_percent: float = Field(ge=0.0, le=100.0)
    ram_percent: float = Field(ge=0.0, le=100.0)
    ram_used_mb: float = Field(ge=0.0)
    ram_total_mb: float = Field(ge=0.0)
    disk_percent: float = Field(ge=0.0, le=100.0)
    disk_read_bytes: int = Field(default=0, ge=0)
    disk_write_bytes: int = Field(default=0, ge=0)
    net_sent_bytes: int = Field(default=0, ge=0)
    net_recv_bytes: int = Field(default=0, ge=0)
    active_bots: int = Field(default=0, ge=0)
    bot_reports: list[dict[str, Any]] = Field(default_factory=list)


class NodeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    node_type: str
    region: str
    provider: str
    base_url: str | None = None
    status: str
    is_primary: bool
    max_bots: int
    active_bots: int
    cpu_percent: float
    ram_percent: float
    ram_used_mb: float
    ram_total_mb: float
    disk_percent: float
    disk_read_bytes: int
    disk_write_bytes: int
    net_sent_bytes: int
    net_recv_bytes: int
    capabilities: dict[str, Any]
    last_heartbeat_at: UTCDatetime | None = None
    created_at: UTCDatetime
    uptime: UptimeSummary | None = None


class NodeJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    bot_id: str
    node_id: str
    version_id: str | None = None
    action: str
    start_cell: int | None = None
    end_cell: int | None = None
    status: str
    payload: dict[str, Any]
    created_at: UTCDatetime


class NodeJobResultRequest(BaseModel):
    status: Literal["running", "completed", "failed", "cancelled"]
    bot_status: str | None = None
    pid: int | None = None
    exit_code: int | None = None
    error: str | None = None
    logs: list[dict[str, Any]] = Field(default_factory=list)
    cpu_percent: float | None = None
    ram_mb: float | None = None


class MetricSampleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    scope: str
    target_id: str
    cpu_percent: float
    ram_percent: float
    ram_mb: float
    disk_read_bps: float
    disk_write_bps: float
    net_rx_bps: float
    net_tx_bps: float
    recorded_at: UTCDatetime


class IncidentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    target_type: str
    target_id: str
    target_name: str
    severity: str
    title: str
    detail: str
    explanation: str
    exit_code: int | None = None
    status: str
    started_at: UTCDatetime
    resolved_at: UTCDatetime | None = None


class AlertRuleCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    target_type: Literal["node", "bot", "all"] = "node"
    target_id: str | None = None
    metric: Literal["cpu_percent", "ram_percent", "ram_mb", "disk_percent"]
    threshold: float = Field(gt=0.0)
    duration_seconds: int = Field(default=0, ge=0, le=3600)
    enabled: bool = True


class AlertRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    target_type: str
    target_id: str | None = None
    metric: str
    threshold: float
    duration_seconds: int
    enabled: bool
    created_at: UTCDatetime


class WebhookCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    provider: Literal["discord", "telegram", "slack", "http"]
    url: str = Field(min_length=8, max_length=1024)
    secret: str | None = Field(default=None, max_length=256)
    events: list[str] = Field(
        default_factory=lambda: [
            "bot.crashed",
            "bot.restarted",
            "bot.online",
            "node.offline",
            "threshold.exceeded",
            "failover.triggered",
        ]
    )
    enabled: bool = True


class WebhookResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    provider: str
    url_masked: str
    events: list[str]
    enabled: bool
    last_status_code: int | None = None
    last_error: str | None = None
    last_triggered_at: UTCDatetime | None = None
    created_at: UTCDatetime


class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    seq: int
    actor_id: str | None = None
    actor_username: str
    actor_role: str
    action: str
    resource_type: str
    resource_id: str | None = None
    outcome: str
    ip_address: str | None = None
    details: dict[str, Any]
    timestamp_iso: str
    prev_hash: str
    entry_hash: str
    created_at: UTCDatetime


class AuditVerifyResponse(BaseModel):
    valid: bool
    total_entries: int
    broken_at_seq: int | None = None
    message: str


class MonitoringOverviewResponse(BaseModel):
    server_time: UTCDatetime
    bots_total: int
    bots_online: int
    bots_degraded: int
    bots_crashed: int
    bots_stopped: int
    nodes_total: int
    nodes_online: int
    nodes_offline: int
    open_incidents: int
    host_cpu_percent: float
    host_ram_percent: float
    host_ram_used_mb: float
    host_ram_total_mb: float
    host_disk_percent: float
    bots: list[BotResponse]
    nodes: list[NodeResponse]
    recent_incidents: list[IncidentResponse]


class BotAccessUpdateRequest(BaseModel):
    """Per-bot end-user access control policy (who is allowed to use the hosted bot)."""

    access_mode: Literal["everyone", "allowlist", "owner_only"] = "everyone"
    allowed_users: list[str] = Field(default_factory=list, max_length=500)
    blocked_users: list[str] = Field(default_factory=list, max_length=500)
    access_denied_message: str = Field(
        default="You do not have permission to use this bot.",
        min_length=1,
        max_length=280,
    )


class TelegramBotInfoResponse(BaseModel):
    """Telegram Bot API 10.5 BotFullInfo summary (token is never returned)."""

    configured: bool
    token_env_key: str | None = None
    bot_id: int | None = None
    first_name: str | None = None
    username: str | None = None
    active_usernames: list[str] = Field(default_factory=list)
    can_join_groups: bool | None = None
    can_read_all_group_messages: bool | None = None
    supports_inline_queries: bool | None = None
    inline_query_placeholder: str | None = None
    needs_inline_query_location: bool | None = None
    has_topics_enabled: bool | None = None
    has_topic_sidebar: bool | None = None
    error: str | None = None


class TelegramBotSettingsUpdateRequest(BaseModel):
    """Telegram Bot API 10.5 setMySettings payload."""

    can_join_groups: bool | None = None
    can_read_all_group_messages: bool | None = None
    supports_inline_queries: bool | None = None
    has_topics_enabled: bool | None = None
    has_topic_sidebar: bool | None = None
    callback_query_mode: Literal["default", "auto", "inline"] | None = None
