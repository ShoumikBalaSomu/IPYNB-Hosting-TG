import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  SERVER_URL_STORAGE_KEY,
  buildApiUrl,
  buildWsUrl,
  clearStoredServerUrl,
  getStoredServerUrl,
  isRemoteStaticHost,
  setStoredServerUrl,
  validateServerUrl,
} from '../src/api/client';
import { AuthView } from '../src/components/AuthView';

describe('runtime remote backend URL override', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    window.localStorage.clear();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('validates allowed origins and rejects insecure or malformed URLs', () => {
    expect(validateServerUrl('https://my-space.hf.space/')).toBe('https://my-space.hf.space');
    expect(validateServerUrl('https://control-plane.onrender.com:8443')).toBe(
      'https://control-plane.onrender.com:8443',
    );
    expect(validateServerUrl('http://localhost:8000/')).toBe('http://localhost:8000');
    expect(validateServerUrl('http://127.0.0.1:8000')).toBe('http://127.0.0.1:8000');

    for (const invalid of [
      '',
      '   ',
      'not-a-url',
      'http://remote.example.com',
      'http://192.168.1.5:8000',
      'ftp://example.com',
      'javascript:alert(1)',
      'https://user:pass@example.com',
      'https://example.com/api',
      'https://example.com?token=1',
      'https://example.com#hash',
    ]) {
      expect(() => validateServerUrl(invalid)).toThrow();
    }
  });

  it('persists override in localStorage and derives API + WS URLs dynamically', () => {
    expect(buildApiUrl('/api/auth/session')).toBe('/api/auth/session');

    const saved = setStoredServerUrl('https://demo-space.hf.space/');
    expect(saved).toBe('https://demo-space.hf.space');
    expect(window.localStorage.getItem(SERVER_URL_STORAGE_KEY)).toBe('https://demo-space.hf.space');
    expect(getStoredServerUrl()).toBe('https://demo-space.hf.space');
    expect(buildApiUrl('/api/bots')).toBe('https://demo-space.hf.space/api/bots');
    expect(buildWsUrl('/ws/events')).toBe('wss://demo-space.hf.space/ws/events');

    setStoredServerUrl('http://localhost:8000');
    expect(buildApiUrl('/api/health')).toBe('http://localhost:8000/api/health');
    expect(buildWsUrl('/ws/events')).toBe('ws://localhost:8000/ws/events');

    clearStoredServerUrl();
    expect(window.localStorage.getItem(SERVER_URL_STORAGE_KEY)).toBeNull();
    expect(buildApiUrl('/api/bots')).toBe('/api/bots');

    // Tampered storage value is rejected and purged automatically
    window.localStorage.setItem(SERVER_URL_STORAGE_KEY, 'http://evil.example.com');
    expect(getStoredServerUrl()).toBe('');
    expect(window.localStorage.getItem(SERVER_URL_STORAGE_KEY)).toBeNull();
  });

  it('identifies remote static hosts cleanly', () => {
    expect(isRemoteStaticHost('shoumikbalasomu.github.io')).toBe(true);
    expect(isRemoteStaticHost('ipynb-host.pages.dev')).toBe(true);
    expect(isRemoteStaticHost('ipynb-host.vercel.app')).toBe(true);
    expect(isRemoteStaticHost('ipynb-host.netlify.app')).toBe(true);

    expect(isRemoteStaticHost('localhost')).toBe(false);
    expect(isRemoteStaticHost('127.0.0.1')).toBe(false);
    expect(isRemoteStaticHost('my-space.hf.space')).toBe(false);
    expect(isRemoteStaticHost('ipynb-control-plane.onrender.com')).toBe(false);
  });

  it('exposes collapsible Connect Remote Backend URL disclosure on AuthView and probes remote session', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === 'https://demo-space.hf.space/api/auth/session') {
        return new Response(
          JSON.stringify({ authenticated: false, has_users: false, session: null }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <AuthView
        hasUsers={true}
        theme="light"
        onToggleTheme={vi.fn()}
        onAuthenticated={vi.fn()}
      />,
    );

    const toggle = screen.getByRole('button', { name: /Connect Remote Backend URL/i });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');

    const urlInput = screen.getByLabelText(/Control Plane Server URL/i);
    fireEvent.change(urlInput, { target: { value: 'http://remote.example.com' } });
    fireEvent.click(screen.getByRole('button', { name: 'Connect Backend' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /Only https:\/\/ URLs \(or http:\/\/localhost \/ http:\/\/127\.0\.0\.1/i,
    );
    expect(window.localStorage.getItem(SERVER_URL_STORAGE_KEY)).toBeNull();

    fireEvent.change(urlInput, { target: { value: 'https://demo-space.hf.space/' } });
    fireEvent.click(screen.getByRole('button', { name: 'Connect Backend' }));

    await waitFor(() => {
      expect(window.localStorage.getItem(SERVER_URL_STORAGE_KEY)).toBe(
        'https://demo-space.hf.space',
      );
    });
    expect(await screen.findByRole('heading', { name: 'Create Initial Admin' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(/Connected to https:\/\/demo-space\.hf\.space/);

    // Reset back to default clears localStorage
    fireEvent.click(screen.getByRole('button', { name: 'Reset Default' }));
    expect(window.localStorage.getItem(SERVER_URL_STORAGE_KEY)).toBeNull();
  });

  it('invokes onAuthenticated immediately if newly connected remote backend already has a valid session', async () => {
    const onAuthenticated = vi.fn();
    const sessionPayload = {
      user: {
        id: 'u-1',
        username: 'remote_admin',
        email: null,
        role: 'admin',
        is_active: true,
        totp_enabled: false,
        created_at: '2026-12-02T00:00:00Z',
        last_login_at: null,
      },
      csrf_token: 'csrf-remote-xyz',
      expires_in: 1800,
      requires_totp: false,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === 'https://authed-space.hf.space/api/auth/session') {
        return new Response(
          JSON.stringify({ authenticated: true, has_users: true, session: sessionPayload }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <AuthView
        hasUsers={true}
        theme="dark"
        onToggleTheme={vi.fn()}
        onAuthenticated={onAuthenticated}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /Connect Remote Backend URL/i }));
    fireEvent.change(screen.getByLabelText(/Control Plane Server URL/i), {
      target: { value: 'https://authed-space.hf.space' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Connect Backend' }));

    await waitFor(() => {
      expect(onAuthenticated).toHaveBeenCalledWith(sessionPayload);
    });
  });
});
