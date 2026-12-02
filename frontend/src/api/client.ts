import type {
  AlertRuleResponse,
  AuditLogResponse,
  AuditVerifyResponse,
  AuthSessionResponse,
  BotAccessUpdatePayload,
  BotLogResponse,
  BotResponse,
  EnvVarResponse,
  EnvVarRevealResponse,
  IncidentResponse,
  MasterKeyRotateResponse,
  MetricSampleResponse,
  MonitoringOverviewResponse,
  NodeResponse,
  NotebookVersionResponse,
  SessionStatusResponse,
  StructuredErrorPayload,
  TelegramBotInfoResponse,
  TelegramBotSettingsPayload,
  TotpEnableResponse,
  TotpSetupResponse,
  UserRole,
  UserSummary,
  WebhookResponse,
} from '../types/api';

export const SERVER_URL_STORAGE_KEY = 'ipynb_host_server_url';

const ENV_API_BASE = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '');
const ENV_WS_BASE = (import.meta.env.VITE_WS_BASE_URL ?? '').replace(/\/$/, '');
const REMOTE_STATIC_HOST_SUFFIXES = [
  '.github.io',
  '.pages.dev',
  '.vercel.app',
  '.netlify.app',
  '.surge.sh',
  '.gitlab.io',
  '.bitbucket.io',
];

const CSRF_COOKIE_NAME = 'ipynb_csrf_token';
const MUTATING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
const REFRESH_EXEMPT_PATHS = new Set([
  '/api/auth/login',
  '/api/auth/register',
  '/api/auth/refresh',
  '/api/auth/logout',
]);

let inMemoryCsrfToken = '';
let refreshPromise: Promise<boolean> | null = null;
let latencyObserver: ((latencyMs: number) => void) | null = null;
let unauthorizedObserver: (() => void) | null = null;

export class ApiClientError extends Error {
  status: number;
  code: string;
  explanation: string;
  traceback: string | null;

  constructor(status: number, payload: StructuredErrorPayload) {
    super(payload.detail);
    this.name = 'ApiClientError';
    this.status = status;
    this.code = payload.code;
    this.explanation = payload.explanation;
    this.traceback = payload.traceback ?? null;
  }
}

export function setCsrfToken(token: string): void {
  inMemoryCsrfToken = token;
}

export function getCsrfToken(): string {
  if (inMemoryCsrfToken) return inMemoryCsrfToken;
  if (typeof document !== 'undefined') {
    const cookies = document.cookie.split(';');
    for (const pair of cookies) {
      const idx = pair.indexOf('=');
      if (idx === -1) continue;
      const name = pair.slice(0, idx).trim();
      if (name === CSRF_COOKIE_NAME) {
        return decodeURIComponent(pair.slice(idx + 1).trim());
      }
    }
  }
  return '';
}

export function setLatencyObserver(fn: ((latencyMs: number) => void) | null): void {
  latencyObserver = fn;
}

export function setUnauthorizedObserver(fn: (() => void) | null): void {
  unauthorizedObserver = fn;
}

export function validateServerUrl(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) {
    throw new Error('Server URL cannot be empty.');
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error(
      'Enter a valid URL such as https://control-plane.onrender.com or http://localhost:8000.',
    );
  }

  if (parsed.username || parsed.password) {
    throw new Error('Server URL must not include embedded credentials.');
  }

  if (parsed.search || parsed.hash || (parsed.pathname !== '' && parsed.pathname !== '/')) {
    throw new Error(
      'Enter only the base server origin (e.g. https://control-plane.onrender.com) without a path, query, or hash.',
    );
  }

  const host = parsed.hostname.toLowerCase();
  const isHttps = parsed.protocol === 'https:';
  const isLocalHttp =
    parsed.protocol === 'http:' && (host === 'localhost' || host === '127.0.0.1');

  if (!isHttps && !isLocalHttp) {
    throw new Error(
      'Only https:// URLs (or http://localhost / http://127.0.0.1 for local development) are permitted.',
    );
  }

  return parsed.origin;
}

export function getStoredServerUrl(): string {
  if (typeof window === 'undefined' || !window.localStorage) {
    return '';
  }
  try {
    const raw = window.localStorage.getItem(SERVER_URL_STORAGE_KEY);
    if (!raw || !raw.trim()) return '';
    return validateServerUrl(raw);
  } catch {
    try {
      window.localStorage.removeItem(SERVER_URL_STORAGE_KEY);
    } catch {
      // Ignore storage access errors in restricted frames.
    }
    return '';
  }
}

export function setStoredServerUrl(raw: string): string {
  const trimmed = raw.trim();
  inMemoryCsrfToken = '';
  if (!trimmed) {
    if (typeof window !== 'undefined' && window.localStorage) {
      try {
        window.localStorage.removeItem(SERVER_URL_STORAGE_KEY);
      } catch {
        // Ignore storage errors.
      }
    }
    return '';
  }

  const normalized = validateServerUrl(trimmed);
  if (typeof window !== 'undefined' && window.localStorage) {
    window.localStorage.setItem(SERVER_URL_STORAGE_KEY, normalized);
  }
  return normalized;
}

export function clearStoredServerUrl(): void {
  setStoredServerUrl('');
}

export function getApiBaseUrl(): string {
  return getStoredServerUrl() || ENV_API_BASE;
}

export function getWsBaseUrl(): string {
  const stored = getStoredServerUrl();
  if (stored) {
    return stored.startsWith('https://')
      ? `wss://${stored.slice('https://'.length)}`
      : `ws://${stored.slice('http://'.length)}`;
  }
  if (ENV_WS_BASE) {
    return ENV_WS_BASE;
  }
  if (ENV_API_BASE && (ENV_API_BASE.startsWith('http://') || ENV_API_BASE.startsWith('https://'))) {
    return ENV_API_BASE.replace(/^http/, 'ws');
  }
  if (typeof window !== 'undefined') {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}`;
  }
  return '';
}

export function isRemoteStaticHost(hostname?: string): boolean {
  const rawHost =
    hostname ?? (typeof window !== 'undefined' ? window.location.hostname : '');
  const normalized = rawHost.trim().toLowerCase();
  if (!normalized) return false;
  return REMOTE_STATIC_HOST_SUFFIXES.some((suffix) => normalized.endsWith(suffix));
}

export function buildApiUrl(path: string): string {
  const base = getApiBaseUrl();
  return `${base}${path}`;
}

export function buildWsUrl(path: string): string {
  const wsBase = getWsBaseUrl();
  return wsBase ? `${wsBase}${path}` : path;
}

async function parseErrorResponse(res: Response): Promise<ApiClientError> {
  try {
    const json = (await res.json()) as Partial<StructuredErrorPayload>;
    return new ApiClientError(res.status, {
      detail: json.detail || res.statusText || `HTTP ${res.status}`,
      explanation:
        json.explanation || 'The server rejected this request. Inspect details and retry.',
      traceback: json.traceback ?? null,
      code: json.code || `http_${res.status}`,
    });
  } catch {
    return new ApiClientError(res.status, {
      detail: res.statusText || `Request failed with status ${res.status}`,
      explanation: 'Check backend availability and try again.',
      traceback: null,
      code: `http_${res.status}`,
    });
  }
}

async function attemptTokenRefresh(): Promise<boolean> {
  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const res = await fetch(buildApiUrl('/api/auth/refresh'), {
          method: 'POST',
          credentials: 'include',
        });
        if (!res.ok) return false;
        const data = (await res.json()) as AuthSessionResponse;
        if (data.csrf_token) {
          setCsrfToken(data.csrf_token);
        }
        return true;
      } catch {
        return false;
      } finally {
        refreshPromise = null;
      }
    })();
  }
  return refreshPromise;
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  retryOnAuth = true,
): Promise<T> {
  const method = (init.method ?? 'GET').toUpperCase();
  const headers = new Headers(init.headers);

  if (MUTATING_METHODS.has(method)) {
    const csrf = getCsrfToken();
    if (csrf) {
      headers.set('X-CSRF-Token', csrf);
    }
  }

  if (
    init.body &&
    !(init.body instanceof FormData) &&
    !headers.has('Content-Type')
  ) {
    headers.set('Content-Type', 'application/json');
  }

  const startedAt = typeof performance !== 'undefined' ? performance.now() : Date.now();
  const res = await fetch(buildApiUrl(path), {
    ...init,
    method,
    headers,
    credentials: 'include',
  });
  const endedAt = typeof performance !== 'undefined' ? performance.now() : Date.now();
  if (latencyObserver) {
    latencyObserver(Math.max(1, Math.round(endedAt - startedAt)));
  }

  if (res.status === 401 && retryOnAuth && !REFRESH_EXEMPT_PATHS.has(path)) {
    const refreshed = await attemptTokenRefresh();
    if (refreshed) {
      return request<T>(path, init, false);
    }
    if (unauthorizedObserver) {
      unauthorizedObserver();
    }
  }

  if (!res.ok) {
    throw await parseErrorResponse(res);
  }

  if (res.status === 204) {
    return undefined as T;
  }

  return (await res.json()) as T;
}

export const authApi = {
  bootstrapStatus: () => request<{ has_users: boolean }>('/api/auth/bootstrap-status', {}, false),
  session: async () => {
    const res = await request<SessionStatusResponse>('/api/auth/session', {}, false);
    if (res.session?.csrf_token) {
      setCsrfToken(res.session.csrf_token);
    }
    return res;
  },
  me: async () => {
    const res = await request<AuthSessionResponse>('/api/auth/me', {}, true);
    setCsrfToken(res.csrf_token);
    return res;
  },
  register: async (payload: { username: string; password: string; email?: string }) => {
    const res = await request<AuthSessionResponse>('/api/auth/register', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    setCsrfToken(res.csrf_token);
    return res;
  },
  login: async (payload: { username: string; password: string; totp_code?: string }) => {
    const res = await request<AuthSessionResponse>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    setCsrfToken(res.csrf_token);
    return res;
  },
  logout: async () => {
    try {
      await request<{ status: string }>('/api/auth/logout', { method: 'POST' }, false);
    } finally {
      setCsrfToken('');
    }
  },
  setupTotp: () => request<TotpSetupResponse>('/api/auth/totp/setup', { method: 'POST' }),
  verifyTotp: (code: string) =>
    request<TotpEnableResponse>('/api/auth/totp/verify', {
      method: 'POST',
      body: JSON.stringify({ code }),
    }),
  disableTotp: (code: string) =>
    request<{ enabled: boolean }>('/api/auth/totp/disable', {
      method: 'POST',
      body: JSON.stringify({ code }),
    }),
  listUsers: () => request<UserSummary[]>('/api/auth/users'),
  updateUserRole: (userId: string, role: UserRole) =>
    request<UserSummary>(`/api/auth/users/${encodeURIComponent(userId)}/role`, {
      method: 'PATCH',
      body: JSON.stringify({ role }),
    }),
};

export const botsApi = {
  list: () => request<BotResponse[]>('/api/bots'),
  get: (botId: string) => request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}`),
  upload: (formData: FormData) =>
    request<BotResponse>('/api/bots/upload', {
      method: 'POST',
      body: formData,
    }),
  importGit: (payload: {
    name: string;
    description?: string;
    git_url: string;
    git_branch?: string;
    git_subpath?: string;
    preferred_node_id?: string;
  }) =>
    request<BotResponse>('/api/bots/import-git', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  delete: (botId: string) =>
    request<{ status: string; bot_id: string }>(`/api/bots/${encodeURIComponent(botId)}`, {
      method: 'DELETE',
    }),
  start: (
    botId: string,
    payload?: {
      run_mode?: 'full' | 'cell_range';
      start_cell?: number | null;
      end_cell?: number | null;
      node_id?: string | null;
    },
  ) =>
    request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}/start`, {
      method: 'POST',
      body: payload ? JSON.stringify(payload) : undefined,
    }),
  stop: (botId: string) =>
    request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}/stop`, { method: 'POST' }),
  restart: (botId: string) =>
    request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}/restart`, { method: 'POST' }),
  kill: (botId: string) =>
    request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}/kill`, { method: 'POST' }),
  runCells: (
    botId: string,
    payload: {
      run_mode: 'cell_range';
      start_cell: number;
      end_cell: number;
      node_id?: string | null;
    },
  ) =>
    request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}/run-cells`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updatePolicy: (
    botId: string,
    payload: {
      restart_policy?: 'always' | 'on-failure' | 'never';
      max_restarts?: number;
      backoff_base_seconds?: number;
      backoff_max_seconds?: number;
      ram_limit_mb?: number;
      cpu_limit_percent?: number;
      preferred_node_id?: string | null;
    },
  ) =>
    request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}/policy`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  updateSchedule: (
    botId: string,
    payload: {
      enabled: boolean;
      cron?: string | null;
      interval_seconds?: number | null;
      run_mode?: 'full' | 'cell_range';
      start_cell?: number | null;
      end_cell?: number | null;
    },
  ) =>
    request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}/schedule`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  listEnv: (botId: string) =>
    request<EnvVarResponse[]>(`/api/bots/${encodeURIComponent(botId)}/env`),
  setEnv: (botId: string, payload: { key: string; value: string }) =>
    request<EnvVarResponse>(`/api/bots/${encodeURIComponent(botId)}/env`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  revealEnv: (botId: string, key: string) =>
    request<EnvVarRevealResponse>(
      `/api/bots/${encodeURIComponent(botId)}/env/${encodeURIComponent(key)}/reveal`,
      { method: 'POST' },
    ),
  deleteEnv: (botId: string, key: string) =>
    request<{ status: string; key: string }>(
      `/api/bots/${encodeURIComponent(botId)}/env/${encodeURIComponent(key)}`,
      { method: 'DELETE' },
    ),
  getLogs: (
    botId: string,
    params: { q?: string; stream?: string; level?: string; limit?: number; offset?: number } = {},
  ) => {
    const sp = new URLSearchParams();
    if (params.q) sp.set('q', params.q);
    if (params.stream) sp.set('stream', params.stream);
    if (params.level) sp.set('level', params.level);
    if (params.limit) sp.set('limit', String(params.limit));
    if (params.offset) sp.set('offset', String(params.offset));
    const qs = sp.toString();
    return request<BotLogResponse[]>(
      `/api/bots/${encodeURIComponent(botId)}/logs${qs ? `?${qs}` : ''}`,
    );
  },
  logDownloadUrl: (botId: string) =>
    buildApiUrl(`/api/bots/${encodeURIComponent(botId)}/logs/download`),
  logSseUrl: (botId: string, sinceId = 0) =>
    buildApiUrl(`/api/bots/${encodeURIComponent(botId)}/logs/stream?since_id=${sinceId}`),
  logWsUrl: (botId: string) => buildWsUrl(`/ws/bots/${encodeURIComponent(botId)}/logs`),
};

export const notebooksApi = {
  listVersions: (botId: string) =>
    request<NotebookVersionResponse[]>(`/api/bots/${encodeURIComponent(botId)}/versions`),
  getVersion: (botId: string, versionId: string) =>
    request<NotebookVersionResponse>(
      `/api/bots/${encodeURIComponent(botId)}/versions/${encodeURIComponent(versionId)}`,
    ),
  uploadVersion: (botId: string, formData: FormData) =>
    request<NotebookVersionResponse>(`/api/bots/${encodeURIComponent(botId)}/versions`, {
      method: 'POST',
      body: formData,
    }),
  rollbackVersion: (botId: string, versionId: string) =>
    request<NotebookVersionResponse>(
      `/api/bots/${encodeURIComponent(botId)}/versions/${encodeURIComponent(versionId)}/rollback`,
      { method: 'POST' },
    ),
};

export const monitoringApi = {
  overview: () => request<MonitoringOverviewResponse>('/api/monitoring/overview'),
  metrics: (params: {
    scope?: 'node' | 'bot';
    target_id?: string;
    minutes?: number;
    limit?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params.scope) sp.set('scope', params.scope);
    if (params.target_id) sp.set('target_id', params.target_id);
    if (params.minutes) sp.set('minutes', String(params.minutes));
    if (params.limit) sp.set('limit', String(params.limit));
    return request<MetricSampleResponse[]>(`/api/monitoring/metrics?${sp.toString()}`);
  },
  incidents: (status: 'open' | 'resolved' | 'all' = 'all') =>
    request<IncidentResponse[]>(`/api/monitoring/incidents?status=${status}`),
  resolveIncident: (incidentId: string) =>
    request<IncidentResponse>(
      `/api/monitoring/incidents/${encodeURIComponent(incidentId)}/resolve`,
      { method: 'POST' },
    ),
  listAlertRules: () => request<AlertRuleResponse[]>('/api/monitoring/alert-rules'),
  createAlertRule: (payload: {
    name: string;
    target_type: 'node' | 'bot' | 'all';
    target_id?: string | null;
    metric: 'cpu_percent' | 'ram_percent' | 'ram_mb' | 'disk_percent';
    threshold: number;
    duration_seconds?: number;
    enabled?: boolean;
  }) =>
    request<AlertRuleResponse>('/api/monitoring/alert-rules', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  deleteAlertRule: (ruleId: string) =>
    request<{ status: string; rule_id: string }>(
      `/api/monitoring/alert-rules/${encodeURIComponent(ruleId)}`,
      { method: 'DELETE' },
    ),
  eventsWsUrl: () => buildWsUrl('/ws/events'),
  eventsSseUrl: () => buildApiUrl('/api/monitoring/stream'),
};

export const nodesApi = {
  list: () => request<NodeResponse[]>('/api/nodes'),
  drain: (nodeId: string) =>
    request<{ status: string; reassigned: Array<{ bot_id: string; to_node_id: string }> }>(
      `/api/nodes/${encodeURIComponent(nodeId)}/drain`,
      { method: 'POST' },
    ),
  delete: (nodeId: string) =>
    request<{ status: string; node_id: string }>(`/api/nodes/${encodeURIComponent(nodeId)}`, {
      method: 'DELETE',
    }),
};

export const webhooksApi = {
  list: () => request<WebhookResponse[]>('/api/webhooks'),
  create: (payload: {
    name: string;
    provider: 'discord' | 'telegram' | 'slack' | 'http';
    url: string;
    secret?: string;
    events?: string[];
    enabled?: boolean;
  }) =>
    request<WebhookResponse>('/api/webhooks', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  test: (webhookId: string) =>
    request<{ ok: boolean; status_code: number | null; error: string | null }>(
      `/api/webhooks/${encodeURIComponent(webhookId)}/test`,
      { method: 'POST' },
    ),
  delete: (webhookId: string) =>
    request<{ status: string; webhook_id: string }>(
      `/api/webhooks/${encodeURIComponent(webhookId)}`,
      { method: 'DELETE' },
    ),
};

export const auditApi = {
  listLogs: (params: { action?: string; limit?: number; offset?: number } = {}) => {
    const sp = new URLSearchParams();
    if (params.action) sp.set('action', params.action);
    if (params.limit) sp.set('limit', String(params.limit));
    if (params.offset) sp.set('offset', String(params.offset));
    const qs = sp.toString();
    return request<AuditLogResponse[]>(`/api/audit/logs${qs ? `?${qs}` : ''}`);
  },
  verifyChain: () => request<AuditVerifyResponse>('/api/audit/verify'),
  rotateMasterKey: (payload: { new_master_key: string; confirm_phrase: string }) =>
    request<MasterKeyRotateResponse>('/api/audit/rotate-master-key', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
};

export function updateBotAccess(
  botId: string,
  payload: BotAccessUpdatePayload,
): Promise<BotResponse> {
  return request<BotResponse>(`/api/bots/${encodeURIComponent(botId)}/access`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export function getBotTelegramInfo(botId: string): Promise<TelegramBotInfoResponse> {
  return request<TelegramBotInfoResponse>(`/api/bots/${encodeURIComponent(botId)}/telegram/info`);
}

export function updateBotTelegramSettings(
  botId: string,
  payload: TelegramBotSettingsPayload,
): Promise<TelegramBotInfoResponse> {
  return request<TelegramBotInfoResponse>(
    `/api/bots/${encodeURIComponent(botId)}/telegram/settings`,
    {
      method: 'PUT',
      body: JSON.stringify(payload),
    },
  );
}
