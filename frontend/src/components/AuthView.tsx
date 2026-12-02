import { useState, type FormEvent } from 'react';
import {
  ApiClientError,
  authApi,
  clearStoredServerUrl,
  getApiBaseUrl,
  getStoredServerUrl,
  isRemoteStaticHost,
  setStoredServerUrl,
} from '../api/client';
import type { AuthSessionResponse } from '../types/api';
import type { ThemeMode } from '../utils/theme';
import { ErrorBanner, type StructuredErrorInfo } from './ErrorBanner';
import { IconServer, IconShield } from './Icons';
import { ThemeToggle } from './ThemeToggle';

interface AuthViewProps {
  hasUsers: boolean;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onAuthenticated: (session: AuthSessionResponse) => void;
}

export function AuthView({
  hasUsers,
  theme,
  onToggleTheme,
  onAuthenticated,
}: AuthViewProps) {
  const [probedHasUsers, setProbedHasUsers] = useState<boolean | null>(null);
  const effectiveHasUsers = probedHasUsers ?? hasUsers;
  const [mode, setMode] = useState<'login' | 'register'>(() =>
    hasUsers ? 'login' : 'register',
  );
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [totpCode, setTotpCode] = useState('');
  const [needsTotp, setNeedsTotp] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<StructuredErrorInfo | null>(null);

  const [serverPanelOpen, setServerPanelOpen] = useState(
    () => isRemoteStaticHost() && !getApiBaseUrl(),
  );
  const [activeServerUrl, setActiveServerUrl] = useState(() => getStoredServerUrl());
  const [serverUrlInput, setServerUrlInput] = useState(() => getStoredServerUrl());
  const [isConnectingServer, setIsConnectingServer] = useState(false);
  const [serverStatus, setServerStatus] = useState<{
    kind: 'success' | 'error' | 'info';
    message: string;
  } | null>(null);

  const probeConfiguredBackend = async (labelUrl: string) => {
    setIsConnectingServer(true);
    try {
      const sessionStatus = await authApi.session();
      if (sessionStatus.authenticated && sessionStatus.session) {
        onAuthenticated(sessionStatus.session);
        return;
      }
      setProbedHasUsers(sessionStatus.has_users);
      setMode(sessionStatus.has_users ? 'login' : 'register');
      setServerStatus({
        kind: 'success',
        message: sessionStatus.has_users
          ? `Connected to ${labelUrl}. Sign in to your account above.`
          : `Connected to ${labelUrl}. No users exist yet — create the initial admin account above.`,
      });
    } catch {
      const originHint =
        typeof window !== 'undefined' ? window.location.origin : 'this origin';
      setServerStatus({
        kind: 'error',
        message: `Saved ${labelUrl}, but /api/auth/session could not be reached. Ensure the backend is running and CORS_ORIGINS allows ${originHint}.`,
      });
    } finally {
      setIsConnectingServer(false);
    }
  };

  const handleSaveServerUrl = async (e: FormEvent) => {
    e.preventDefault();
    setServerStatus(null);
    setError(null);

    const trimmed = serverUrlInput.trim();
    if (!trimmed) {
      if (activeServerUrl) {
        await handleResetServerUrl();
        return;
      }
      setServerStatus({
        kind: 'error',
        message:
          'Enter an https:// backend URL (or http://localhost / http://127.0.0.1 for local development).',
      });
      return;
    }

    let normalized: string;
    try {
      normalized = setStoredServerUrl(trimmed);
    } catch (err) {
      setServerStatus({
        kind: 'error',
        message: err instanceof Error ? err.message : 'Invalid backend server URL.',
      });
      return;
    }

    setActiveServerUrl(normalized);
    setServerUrlInput(normalized);
    await probeConfiguredBackend(normalized);
  };

  const handleResetServerUrl = async () => {
    clearStoredServerUrl();
    setActiveServerUrl('');
    setServerUrlInput('');
    setProbedHasUsers(null);
    setServerStatus({
      kind: 'info',
      message: 'Cleared custom backend URL. Reverted to default origin.',
    });
    try {
      const sessionStatus = await authApi.session();
      if (sessionStatus.authenticated && sessionStatus.session) {
        onAuthenticated(sessionStatus.session);
        return;
      }
      setProbedHasUsers(sessionStatus.has_users);
      setMode(sessionStatus.has_users ? 'login' : 'register');
    } catch {
      // Keep default fallback state on static hosts without same-origin backend.
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsSubmitting(true);

    try {
      const session =
        mode === 'register'
          ? await authApi.register({
              username: username.trim(),
              password,
              email: email.trim() || undefined,
            })
          : await authApi.login({
              username: username.trim(),
              password,
              totp_code: totpCode.trim() || undefined,
            });
      onAuthenticated(session);
    } catch (err) {
      if (err instanceof ApiClientError) {
        if (err.code === 'totp_required') {
          setNeedsTotp(true);
        }
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      } else {
        setError({
          message: 'Unable to reach the control plane.',
          explanation: activeServerUrl
            ? `Could not reach ${activeServerUrl}. Verify the backend is awake and CORS_ORIGINS includes this page origin.`
            : isRemoteStaticHost()
              ? 'No backend API was found at this static host. Expand "Connect Remote Backend URL" below to connect to your Hugging Face Space, Render, or Cloudflare Tunnel server.'
              : 'Check that the FastAPI backend is running and reachable.',
        });
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen bg-[var(--bg-canvas)] text-[var(--text-primary)] flex flex-col">
      <header className="px-6 py-4 flex items-center justify-between border-b border-[var(--border-hairline)] bg-[var(--bg-surface)]">
        <div className="flex items-center gap-2.5">
          <div className="w-9 h-9 rounded-lg bg-sky-700 text-white flex items-center justify-center">
            <IconShield className="w-5 h-5" />
          </div>
          <div>
            <span className="font-semibold text-sm tracking-tight" translate="no">
              IPYNB Host
            </span>
            <p className="text-xs text-[var(--text-secondary)]">
              Federated Notebook Bot Control Plane
            </p>
          </div>
        </div>
        <ThemeToggle theme={theme} onToggle={onToggleTheme} />
      </header>

      <main id="main-content" className="flex-1 flex items-center justify-center px-4 py-10">
        <div className="w-full max-w-md rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] shadow-sm p-6 sm:p-8">
          <div className="flex items-center justify-between gap-3 mb-6">
            <div>
              <h1 className="text-xl font-semibold text-balance">
                {mode === 'register'
                  ? effectiveHasUsers
                    ? 'Create Operator Account'
                    : 'Create Initial Admin'
                  : 'Sign In to Control Plane'}
              </h1>
              <p className="mt-1 text-sm text-[var(--text-secondary)]">
                {mode === 'register' && !effectiveHasUsers
                  ? 'First account receives Admin privileges to manage nodes, secrets, and bots.'
                  : 'Authenticated sessions use HttpOnly JWT cookies and CSRF protection.'}
              </p>
            </div>
          </div>

          <div
            role="tablist"
            aria-label="Authentication mode"
            className="grid grid-cols-2 gap-1 p-1 rounded-lg bg-[var(--bg-subtle)] border border-[var(--border-hairline)] mb-5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'login'}
              onClick={() => {
                setMode('login');
                setError(null);
              }}
              className={`min-h-[40px] rounded-md text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
                mode === 'login'
                  ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              Sign In
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'register'}
              onClick={() => {
                setMode('register');
                setError(null);
                setNeedsTotp(false);
              }}
              className={`min-h-[40px] rounded-md text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
                mode === 'register'
                  ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              {effectiveHasUsers ? 'Register' : 'Bootstrap Admin'}
            </button>
          </div>

          {error ? (
            <div className="mb-4">
              <ErrorBanner error={error} onDismiss={() => setError(null)} />
            </div>
          ) : null}

          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label
                htmlFor="auth-username"
                className="block text-sm font-medium mb-1.5"
              >
                Username
              </label>
              <input
                id="auth-username"
                name="username"
                type="text"
                required
                minLength={3}
                autoComplete="username"
                spellCheck={false}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="admin_operator…"
                className="w-full min-h-[42px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
              />
            </div>

            {mode === 'register' ? (
              <div>
                <label
                  htmlFor="auth-email"
                  className="block text-sm font-medium mb-1.5"
                >
                  Email (optional)
                </label>
                <input
                  id="auth-email"
                  name="email"
                  type="email"
                  autoComplete="email"
                  spellCheck={false}
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="ops@example.com…"
                  className="w-full min-h-[42px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                />
              </div>
            ) : null}

            <div>
              <label
                htmlFor="auth-password"
                className="block text-sm font-medium mb-1.5"
              >
                Password
              </label>
              <input
                id="auth-password"
                name="password"
                type="password"
                required
                minLength={8}
                autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Minimum 8 characters…"
                className="w-full min-h-[42px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
              />
            </div>

            {mode === 'login' && needsTotp ? (
              <div>
                <label
                  htmlFor="auth-totp"
                  className="block text-sm font-medium mb-1.5"
                >
                  Authenticator or Backup Code
                </label>
                <input
                  id="auth-totp"
                  name="totp_code"
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  spellCheck={false}
                  value={totpCode}
                  onChange={(e) => setTotpCode(e.target.value)}
                  placeholder="123456 or ABCD-EFGH…"
                  className="w-full min-h-[42px] px-3 py-2 rounded-lg border border-sky-400 dark:border-sky-600 bg-[var(--bg-canvas)] font-mono text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                />
              </div>
            ) : null}

            <button
              type="submit"
              disabled={isSubmitting}
              className="touch-target w-full min-h-[44px] px-4 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-sm font-semibold transition-colors disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 focus-visible:ring-offset-2"
            >
              {isSubmitting
                ? mode === 'register'
                  ? 'Creating Account…'
                  : 'Signing In…'
                : mode === 'register'
                  ? effectiveHasUsers
                    ? 'Create Account'
                    : 'Create Admin Account'
                  : 'Sign In'}
            </button>
          </form>

          <div className="mt-6 pt-5 border-t border-[var(--border-hairline)]">
            <button
              type="button"
              aria-expanded={serverPanelOpen}
              aria-controls="remote-backend-panel"
              onClick={() => setServerPanelOpen((prev) => !prev)}
              className="touch-target w-full min-h-[40px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-subtle)] hover:bg-[var(--bg-canvas)] text-left flex items-center justify-between gap-2 text-xs font-medium text-[var(--text-primary)] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            >
              <span className="inline-flex items-center gap-2 min-w-0">
                <IconServer className="w-4 h-4 text-[var(--accent-primary)] shrink-0" />
                <span className="truncate">Connect Remote Backend URL</span>
              </span>
              <span className="shrink-0 text-[11px] font-mono text-[var(--text-secondary)]">
                {activeServerUrl ? 'Custom' : serverPanelOpen ? 'Hide' : 'Configure'}
              </span>
            </button>

            {activeServerUrl && !serverPanelOpen ? (
              <p className="mt-2 text-[11px] font-mono text-[var(--text-secondary)] truncate">
                Target: {activeServerUrl}
              </p>
            ) : null}

            {serverPanelOpen ? (
              <div
                id="remote-backend-panel"
                className="mt-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5 space-y-3"
              >
                <p className="text-xs text-[var(--text-secondary)] leading-relaxed">
                  Point this UI to a Hugging Face Space, Render Control Plane, or Cloudflare Tunnel
                  backend without rebuilding. Only <code className="font-mono">https://</code> (or{' '}
                  <code className="font-mono">http://localhost</code> /{' '}
                  <code className="font-mono">127.0.0.1</code>) origins are accepted.
                </p>

                <form onSubmit={handleSaveServerUrl} noValidate className="space-y-2.5">
                  <div>
                    <label
                      htmlFor="remote-backend-url"
                      className="block text-xs font-medium mb-1"
                    >
                      Control Plane Server URL
                    </label>
                    <input
                      id="remote-backend-url"
                      name="serverUrl"
                      type="url"
                      inputMode="url"
                      spellCheck={false}
                      autoComplete="url"
                      value={serverUrlInput}
                      onChange={(e) => setServerUrlInput(e.target.value)}
                      placeholder="https://your-space.hf.space"
                      className="w-full min-h-[40px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                    />
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="submit"
                      disabled={isConnectingServer}
                      className="touch-target min-h-[38px] px-3.5 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold transition-colors disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
                    >
                      {isConnectingServer ? 'Connecting…' : 'Connect Backend'}
                    </button>

                    {activeServerUrl ? (
                      <button
                        type="button"
                        onClick={() => void handleResetServerUrl()}
                        disabled={isConnectingServer}
                        className="touch-target min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium text-[var(--text-primary)] transition-colors disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                      >
                        Reset Default
                      </button>
                    ) : null}
                  </div>
                </form>

                {serverStatus ? (
                  <div
                    role={serverStatus.kind === 'error' ? 'alert' : 'status'}
                    aria-live="polite"
                    className={`rounded-lg border px-3 py-2 text-xs leading-relaxed ${
                      serverStatus.kind === 'success'
                        ? 'border-emerald-300 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-950/60 text-emerald-900 dark:text-emerald-100'
                        : serverStatus.kind === 'error'
                          ? 'border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/60 text-rose-900 dark:text-rose-100'
                          : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-primary)]'
                    }`}
                  >
                    {serverStatus.message}
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        </div>
      </main>
    </div>
  );
}
