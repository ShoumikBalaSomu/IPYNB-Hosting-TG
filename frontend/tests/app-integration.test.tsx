import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';

const MOCK_ADMIN = {
  id: 'user-1',
  username: 'admin_ops',
  email: 'ops@example.com',
  role: 'admin',
  is_active: true,
  totp_enabled: false,
  created_at: '2026-12-01T10:00:00Z',
  last_login_at: '2026-12-01T12:00:00Z',
};

const MOCK_OVERVIEW = {
  server_time: '2026-12-01T12:00:00Z',
  bots_total: 2,
  bots_online: 1,
  bots_degraded: 0,
  bots_crashed: 0,
  bots_stopped: 1,
  nodes_total: 1,
  nodes_online: 1,
  nodes_offline: 0,
  open_incidents: 0,
  host_cpu_percent: 18.4,
  host_ram_percent: 42.1,
  host_ram_used_mb: 3450,
  host_ram_total_mb: 8192,
  host_disk_percent: 33.2,
  bots: [
    {
      id: 'bot-1',
      name: 'heartbeat_bot',
      description: 'Health check runner',
      source_type: 'upload',
      git_url: null,
      git_branch: null,
      git_subpath: null,
      active_version_id: 'ver-1',
      assigned_node_id: 'node-1',
      preferred_node_id: null,
      status: 'Online',
      desired_state: 'running',
      pid: 4123,
      last_exit_code: 0,
      last_error: null,
      last_error_explanation: null,
      restart_policy: 'on-failure',
      max_restarts: 5,
      restart_count: 0,
      backoff_base_seconds: 1,
      backoff_max_seconds: 60,
      run_mode: 'full',
      start_cell: null,
      end_cell: null,
      schedule_cron: null,
      schedule_interval_seconds: null,
      schedule_enabled: false,
      next_run_at: null,
      last_started_at: '2026-12-01T11:55:00Z',
      last_stopped_at: null,
      last_heartbeat_at: '2026-12-01T11:59:58Z',
      cpu_percent: 2.5,
      ram_mb: 22.4,
      ram_limit_mb: 512,
      cpu_limit_percent: 100,
      venv_status: 'ready',
      created_at: '2026-12-01T11:00:00Z',
      updated_at: '2026-12-01T11:59:58Z',
      uptime: { uptime_24h: 99.98, uptime_7d: 99.95, uptime_30d: 99.91, total_checks: 400 },
      ast_risk_level: 'none',
      ast_warning_count: 0,
    },
    {
      id: 'bot-2',
      name: 'stopped_worker',
      description: 'Standby worker',
      source_type: 'upload',
      git_url: null,
      git_branch: null,
      git_subpath: null,
      active_version_id: 'ver-2',
      assigned_node_id: 'node-1',
      preferred_node_id: null,
      status: 'Stopped',
      desired_state: 'stopped',
      pid: null,
      last_exit_code: 0,
      last_error: null,
      last_error_explanation: null,
      restart_policy: 'on-failure',
      max_restarts: 5,
      restart_count: 0,
      backoff_base_seconds: 1,
      backoff_max_seconds: 60,
      run_mode: 'full',
      start_cell: null,
      end_cell: null,
      schedule_cron: null,
      schedule_interval_seconds: null,
      schedule_enabled: false,
      next_run_at: null,
      last_started_at: null,
      last_stopped_at: '2026-12-01T11:40:00Z',
      last_heartbeat_at: null,
      cpu_percent: 0,
      ram_mb: 0,
      ram_limit_mb: 512,
      cpu_limit_percent: 100,
      venv_status: 'ready',
      created_at: '2026-12-01T11:00:00Z',
      updated_at: '2026-12-01T11:40:00Z',
      uptime: { uptime_24h: 100, uptime_7d: 100, uptime_30d: 100, total_checks: 20 },
      ast_risk_level: 'none',
      ast_warning_count: 0,
    },
  ],
  nodes: [
    {
      id: 'node-1',
      name: 'local-control-plane',
      node_type: 'local',
      region: 'local',
      provider: 'local',
      base_url: null,
      status: 'Online',
      is_primary: true,
      max_bots: 20,
      active_bots: 1,
      cpu_percent: 18.4,
      ram_percent: 42.1,
      ram_used_mb: 3450,
      ram_total_mb: 8192,
      disk_percent: 33.2,
      disk_read_bytes: 102400,
      disk_write_bytes: 204800,
      net_sent_bytes: 512000,
      net_recv_bytes: 1024000,
      capabilities: { engine: 'ast_python_worker' },
      last_heartbeat_at: '2026-12-01T11:59:58Z',
      created_at: '2026-12-01T10:00:00Z',
      uptime: { uptime_24h: 100, uptime_7d: 100, uptime_30d: 100, total_checks: 500 },
    },
  ],
  recent_incidents: [],
};

class MockWebSocket {
  onopen: (() => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  close() {}
}

describe('App integration & UX invariants', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/');
    vi.stubGlobal('WebSocket', MockWebSocket);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('shows initial bootstrap admin registration when no users exist', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/auth/session')) {
        return new Response(
          JSON.stringify({ authenticated: false, has_users: false, session: null }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<App />);
    expect(await screen.findByRole('heading', { name: 'Create Initial Admin' })).toBeInTheDocument();
  });

  it('renders 3 core overview questions and rolls back optimistic Start failure with plain-English error + CSRF header', async () => {
    let seenCsrfHeader = '';
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/auth/session')) {
        return new Response(
          JSON.stringify({
            authenticated: true,
            has_users: true,
            session: {
              user: MOCK_ADMIN,
              csrf_token: 'csrf-test-token-123',
              expires_in: 1800,
              requires_totp: false,
            },
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/monitoring/overview')) {
        return new Response(JSON.stringify(MOCK_OVERVIEW), { status: 200 });
      }
      if (url.includes('/api/monitoring/metrics')) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith('/api/bots/bot-2/start')) {
        const hdrs = new Headers(init?.headers);
        seenCsrfHeader = hdrs.get('X-CSRF-Token') ?? '';
        return new Response(
          JSON.stringify({
            detail: 'Sandbox memory quota exceeded',
            explanation: 'Raise the bot RAM limit or drain an overloaded node.',
            traceback: 'RuntimeError: OOM limit reached',
            code: 'quota_exceeded',
          }),
          { status: 400 },
        );
      }
      return new Response('[]', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<App />);

    expect(await screen.findByRole('heading', { name: 'Are My Bots Up?' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'How Healthy Are My Servers?' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'What Needs Attention Now?' })).toBeInTheDocument();
    expect(await screen.findByText('heartbeat_bot')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'local-control-plane' })).toBeInTheDocument();

    const startBtn = screen.getByRole('button', { name: 'Start' });
    fireEvent.click(startBtn);

    await waitFor(() => {
      expect(screen.getByText(/Sandbox memory quota exceeded/)).toBeInTheDocument();
    });
    expect(seenCsrfHeader).toBe('csrf-test-token-123');
    expect(screen.getByText(/Raise the bot RAM limit/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Show raw traceback/i }));
    expect(screen.getByText(/RuntimeError: OOM limit reached/)).toBeInTheDocument();
  });

  it('masks encrypted env vars until explicit reveal and enforces Poka-Yoke on Master Key Rotation', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/auth/session')) {
        return new Response(
          JSON.stringify({
            authenticated: true,
            has_users: true,
            session: {
              user: MOCK_ADMIN,
              csrf_token: 'csrf-env-456',
              expires_in: 1800,
              requires_totp: false,
            },
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/monitoring/overview')) {
        return new Response(JSON.stringify(MOCK_OVERVIEW), { status: 200 });
      }
      if (url.includes('/api/monitoring/metrics')) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith('/api/bots/bot-1/logs?limit=200')) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith('/api/bots/bot-1/env')) {
        return new Response(
          JSON.stringify([
            {
              id: 'env-1',
              bot_id: 'bot-1',
              key: 'BOT_SECRET',
              masked_value: 'sk-...9z1q',
              key_version: 1,
              updated_at: '2026-12-01T12:00:00Z',
            },
          ]),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/bots/bot-1/env/BOT_SECRET/reveal')) {
        return new Response(
          JSON.stringify({ key: 'BOT_SECRET', value: 'sk-super-secret-value-9z1q' }),
          { status: 200 },
        );
      }
      return new Response('[]', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<App />);
    expect(await screen.findByText('heartbeat_bot')).toBeInTheDocument();

    // Open bot drawer -> Encrypted Env Vars
    const consoleBtns = screen.getAllByRole('button', { name: /Console & Control/i });
    fireEvent.click(consoleBtns[0]!);
    fireEvent.click(await screen.findByRole('tab', { name: 'Encrypted Env Vars' }));

    expect(await screen.findByText('BOT_SECRET')).toBeInTheDocument();
    expect(screen.queryByText('sk-super-secret-value-9z1q')).not.toBeInTheDocument();
    expect(screen.getByText(/••••••••••••/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Reveal' }));
    expect(await screen.findByText('sk-super-secret-value-9z1q')).toBeInTheDocument();

    // Close drawer, open Security & Audit -> Master Key Rotation Poka-Yoke
    fireEvent.click(screen.getByRole('button', { name: /Close heartbeat_bot/i }));
    fireEvent.click(screen.getByRole('button', { name: /Security & Audit/i }));
    fireEvent.click(await screen.findByRole('tab', { name: 'Master Key Rotation' }));

    const keyInput = screen.getByLabelText(/New Master Key/i);
    fireEvent.change(keyInput, {
      target: { value: '0123456789abcdef0123456789abcdef01234567' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Rotate Master Key' }));

    const dialog = await screen.findByRole('dialog', { name: 'Confirm Master Key Rotation' });
    const confirmBtn = dialog.querySelector('button[type="submit"]') as HTMLButtonElement;
    expect(confirmBtn).toBeDisabled();

    const phraseInput = screen.getByPlaceholderText('ROTATE…');
    fireEvent.change(phraseInput, { target: { value: 'ROTATE' } });
    expect(confirmBtn).toBeEnabled();
  });

  it('configures per-bot access policy and Telegram Bot API 10.5 setMySettings with CSRF header', async () => {
    let savedAccessBody = '';
    let savedTgBody = '';
    let accessCsrf = '';

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/auth/session')) {
        return new Response(
          JSON.stringify({
            authenticated: true,
            has_users: true,
            session: {
              user: MOCK_ADMIN,
              csrf_token: 'csrf-tg-789',
              expires_in: 1800,
              requires_totp: false,
            },
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/monitoring/overview')) {
        return new Response(JSON.stringify(MOCK_OVERVIEW), { status: 200 });
      }
      if (url.includes('/api/monitoring/metrics')) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith('/api/bots/bot-1/logs?limit=200')) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith('/api/bots/bot-1/access')) {
        accessCsrf = new Headers(init?.headers).get('X-CSRF-Token') ?? '';
        savedAccessBody = String(init?.body ?? '');
        return new Response(
          JSON.stringify({
            ...MOCK_OVERVIEW.bots[0],
            access_mode: 'allowlist',
            allowed_users: ['123456789', '@alice'],
            blocked_users: ['999'],
            access_denied_message: 'Private team bot.',
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/bots/bot-1/telegram/info')) {
        return new Response(
          JSON.stringify({
            configured: true,
            token_env_key: 'TELEGRAM_BOT_TOKEN',
            bot_id: 998877,
            first_name: 'StarterBot',
            username: 'starter_demo_bot',
            active_usernames: ['starter_demo_bot'],
            can_join_groups: true,
            can_read_all_group_messages: false,
            supports_inline_queries: false,
            inline_query_placeholder: null,
            needs_inline_query_location: false,
            has_topics_enabled: true,
            has_topic_sidebar: true,
            error: null,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/bots/bot-1/telegram/settings')) {
        savedTgBody = String(init?.body ?? '');
        return new Response(
          JSON.stringify({
            configured: true,
            token_env_key: 'TELEGRAM_BOT_TOKEN',
            bot_id: 998877,
            first_name: 'StarterBot',
            username: 'starter_demo_bot',
            active_usernames: ['starter_demo_bot'],
            can_join_groups: true,
            can_read_all_group_messages: false,
            supports_inline_queries: true,
            inline_query_placeholder: null,
            needs_inline_query_location: false,
            has_topics_enabled: true,
            has_topic_sidebar: true,
            error: null,
          }),
          { status: 200 },
        );
      }
      return new Response('[]', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<App />);
    expect(await screen.findByText('heartbeat_bot')).toBeInTheDocument();

    const consoleBtns = screen.getAllByRole('button', { name: /Console & Control/i });
    fireEvent.click(consoleBtns[0]!);
    fireEvent.click(await screen.findByRole('tab', { name: 'Access & Telegram 10.5' }));

    expect(await screen.findByText('@starter_demo_bot')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: /Specific Users/i }));
    fireEvent.change(screen.getByLabelText(/Allowed Users \/ Chats/i), {
      target: { value: '123456789, @Alice' },
    });
    fireEvent.change(screen.getByLabelText(/Blocked Users \/ Chats/i), {
      target: { value: '999' },
    });
    fireEvent.change(screen.getByLabelText(/Access Denied Reply Message/i), {
      target: { value: 'Private team bot.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save Access Policy' }));

    expect(
      await screen.findByText(/Access policy saved\. Restart the bot to apply/i),
    ).toBeInTheDocument();
    expect(accessCsrf).toBe('csrf-tg-789');
    expect(JSON.parse(savedAccessBody)).toEqual({
      access_mode: 'allowlist',
      allowed_users: ['123456789', '@Alice'],
      blocked_users: ['999'],
      access_denied_message: 'Private team bot.',
    });

    fireEvent.click(screen.getByLabelText(/Inline query mode/i));
    fireEvent.click(screen.getByRole('button', { name: 'Save to Telegram (Bot API 10.5)' }));
    expect(
      await screen.findByText(/Telegram Bot API 10\.5 settings updated live via setMySettings/i),
    ).toBeInTheDocument();
    expect(JSON.parse(savedTgBody)).toMatchObject({
      supports_inline_queries: true,
      has_topics_enabled: true,
      has_topic_sidebar: true,
    });
  });
});
