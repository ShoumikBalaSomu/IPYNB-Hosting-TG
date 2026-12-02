export type UserRole = 'admin' | 'operator' | 'viewer';

export interface StructuredErrorPayload {
  detail: string;
  explanation: string;
  traceback?: string | null;
  code: string;
}

export interface UserSummary {
  id: string;
  username: string;
  email: string | null;
  role: UserRole;
  is_active: boolean;
  totp_enabled: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface AuthSessionResponse {
  user: UserSummary;
  csrf_token: string;
  expires_in: number;
  requires_totp: boolean;
}

export interface SessionStatusResponse {
  authenticated: boolean;
  has_users: boolean;
  session: AuthSessionResponse | null;
}

export interface TotpSetupResponse {
  secret: string;
  provisioning_uri: string;
  qr_svg_data_uri: string | null;
}

export interface TotpEnableResponse {
  enabled: boolean;
  backup_codes: string[];
}

export interface UptimeSummary {
  uptime_24h: number;
  uptime_7d: number;
  uptime_30d: number;
  total_checks: number;
}

export interface BotResponse {
  id: string;
  name: string;
  description: string;
  source_type: string;
  git_url: string | null;
  git_branch: string | null;
  git_subpath: string | null;
  active_version_id: string | null;
  assigned_node_id: string | null;
  preferred_node_id: string | null;
  status: string;
  desired_state: string;
  pid: number | null;
  last_exit_code: number | null;
  last_error: string | null;
  last_error_explanation: string | null;
  restart_policy: 'always' | 'on-failure' | 'never' | string;
  max_restarts: number;
  restart_count: number;
  backoff_base_seconds: number;
  backoff_max_seconds: number;
  run_mode: 'full' | 'cell_range' | string;
  start_cell: number | null;
  end_cell: number | null;
  schedule_cron: string | null;
  schedule_interval_seconds: number | null;
  schedule_enabled: boolean;
  next_run_at: string | null;
  last_started_at: string | null;
  last_stopped_at: string | null;
  last_heartbeat_at: string | null;
  cpu_percent: number;
  ram_mb: number;
  ram_limit_mb: number;
  cpu_limit_percent: number;
  access_mode?: 'everyone' | 'allowlist' | 'owner_only' | string;
  allowed_users?: string[];
  blocked_users?: string[];
  access_denied_message?: string;
  venv_status: string;
  created_at: string;
  updated_at: string;
  uptime: UptimeSummary | null;
  ast_risk_level: string | null;
  ast_warning_count: number;
}

export interface NotebookCellView {
  index: number;
  cell_type: string;
  source: string;
  outputs_summary: string[];
  execution_count: number | null;
}

export interface AstFindingView {
  severity: string;
  rule_id: string;
  message: string;
  line?: number | null;
  cell_index?: number | null;
  snippet?: string | null;
}

export interface NotebookVersionResponse {
  id: string;
  bot_id: string;
  version_number: number;
  filename: string;
  sha256: string;
  size_bytes: number;
  cell_count: number;
  detected_packages: string[];
  ast_findings: AstFindingView[];
  ast_risk_level: string;
  created_by: string | null;
  commit_message: string;
  created_at: string;
  cells: NotebookCellView[] | null;
}

export interface EnvVarResponse {
  id: string;
  bot_id: string;
  key: string;
  masked_value: string;
  key_version: number;
  updated_at: string;
}

export interface EnvVarRevealResponse {
  key: string;
  value: string;
}

export interface MasterKeyRotateResponse {
  rotated_env_vars: number;
  rotated_totp_secrets: number;
  rotated_webhooks: number;
  new_key_version: number;
}

export interface BotLogResponse {
  id: number;
  bot_id: string;
  run_id: string | null;
  stream: string;
  level: string;
  cell_index: number | null;
  message: string;
  created_at: string;
}

export interface NodeResponse {
  id: string;
  name: string;
  node_type: string;
  region: string;
  provider: string;
  base_url: string | null;
  status: string;
  is_primary: boolean;
  max_bots: number;
  active_bots: number;
  cpu_percent: number;
  ram_percent: number;
  ram_used_mb: number;
  ram_total_mb: number;
  disk_percent: number;
  disk_read_bytes: number;
  disk_write_bytes: number;
  net_sent_bytes: number;
  net_recv_bytes: number;
  capabilities: Record<string, unknown>;
  last_heartbeat_at: string | null;
  created_at: string;
  uptime: UptimeSummary | null;
}

export interface MetricSampleResponse {
  id: number;
  scope: string;
  target_id: string;
  cpu_percent: number;
  ram_percent: number;
  ram_mb: number;
  disk_read_bps: number;
  disk_write_bps: number;
  net_rx_bps: number;
  net_tx_bps: number;
  recorded_at: string;
}

export interface IncidentResponse {
  id: string;
  target_type: string;
  target_id: string;
  target_name: string;
  severity: string;
  title: string;
  detail: string;
  explanation: string;
  exit_code: number | null;
  status: string;
  started_at: string;
  resolved_at: string | null;
}

export interface AlertRuleResponse {
  id: string;
  name: string;
  target_type: 'node' | 'bot' | 'all' | string;
  target_id: string | null;
  metric: 'cpu_percent' | 'ram_percent' | 'ram_mb' | 'disk_percent' | string;
  threshold: number;
  duration_seconds: number;
  enabled: boolean;
  created_at: string;
}

export interface WebhookResponse {
  id: string;
  name: string;
  provider: 'discord' | 'telegram' | 'slack' | 'http' | string;
  url_masked: string;
  events: string[];
  enabled: boolean;
  last_status_code: number | null;
  last_error: string | null;
  last_triggered_at: string | null;
  created_at: string;
}

export interface AuditLogResponse {
  id: number;
  seq: number;
  actor_id: string | null;
  actor_username: string;
  actor_role: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  outcome: string;
  ip_address: string | null;
  details: Record<string, unknown>;
  timestamp_iso: string;
  prev_hash: string;
  entry_hash: string;
  created_at: string;
}

export interface AuditVerifyResponse {
  valid: boolean;
  total_entries: number;
  broken_at_seq: number | null;
  message: string;
}

export interface MonitoringOverviewResponse {
  server_time: string;
  bots_total: number;
  bots_online: number;
  bots_degraded: number;
  bots_crashed: number;
  bots_stopped: number;
  nodes_total: number;
  nodes_online: number;
  nodes_offline: number;
  open_incidents: number;
  host_cpu_percent: number;
  host_ram_percent: number;
  host_ram_used_mb: number;
  host_ram_total_mb: number;
  host_disk_percent: number;
  bots: BotResponse[];
  nodes: NodeResponse[];
  recent_incidents: IncidentResponse[];
}

export interface WsEventPayload<T = Record<string, unknown>> {
  channel?: string;
  event: string;
  data: T;
  timestamp?: string;
}

export interface BotAccessUpdatePayload {
  access_mode: 'everyone' | 'allowlist' | 'owner_only';
  allowed_users: string[];
  blocked_users: string[];
  access_denied_message: string;
}

export interface TelegramBotInfoResponse {
  configured: boolean;
  token_env_key: string | null;
  bot_id: number | null;
  first_name: string | null;
  username: string | null;
  active_usernames: string[];
  can_join_groups: boolean | null;
  can_read_all_group_messages: boolean | null;
  supports_inline_queries: boolean | null;
  inline_query_placeholder: string | null;
  needs_inline_query_location: boolean | null;
  has_topics_enabled: boolean | null;
  has_topic_sidebar: boolean | null;
  error: string | null;
}

export interface TelegramBotSettingsPayload {
  can_join_groups?: boolean;
  can_read_all_group_messages?: boolean;
  supports_inline_queries?: boolean;
  has_topics_enabled?: boolean;
  has_topic_sidebar?: boolean;
  callback_query_mode?: 'default' | 'auto' | 'inline';
}
