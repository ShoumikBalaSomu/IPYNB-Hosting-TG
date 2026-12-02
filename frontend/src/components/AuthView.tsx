import { useState, type FormEvent } from 'react';
import { ApiClientError, authApi } from '../api/client';
import type { AuthSessionResponse } from '../types/api';
import type { ThemeMode } from '../utils/theme';
import { ErrorBanner, type StructuredErrorInfo } from './ErrorBanner';
import { IconShield } from './Icons';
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
          explanation: 'Check that the FastAPI backend is running and reachable.',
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
                  ? hasUsers
                    ? 'Create Operator Account'
                    : 'Create Initial Admin'
                  : 'Sign In to Control Plane'}
              </h1>
              <p className="mt-1 text-sm text-[var(--text-secondary)]">
                {mode === 'register' && !hasUsers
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
              {hasUsers ? 'Register' : 'Bootstrap Admin'}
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
                  ? hasUsers
                    ? 'Create Account'
                    : 'Create Admin Account'
                  : 'Sign In'}
            </button>
          </form>
        </div>
      </main>
    </div>
  );
}
