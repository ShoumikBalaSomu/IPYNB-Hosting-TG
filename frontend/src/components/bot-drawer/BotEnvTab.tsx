import { useEffect, useState, type FormEvent } from 'react';
import { ApiClientError, botsApi } from '../../api/client';
import type { EnvVarResponse } from '../../types/api';
import { formatDateTime } from '../../utils/format';
import { ErrorBanner, type StructuredErrorInfo } from '../ErrorBanner';
import { IconCopy, IconEye, IconKey, IconTrash } from '../Icons';

interface BotEnvTabProps {
  botId: string;
  canOperate: boolean;
}

export function BotEnvTab({ botId, canOperate }: BotEnvTabProps) {
  const [vars, setVars] = useState<EnvVarResponse[]>([]);
  const [revealed, setRevealed] = useState<Record<string, string>>({});
  const [keyInput, setKeyInput] = useState('');
  const [valueInput, setValueInput] = useState('');
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [error, setError] = useState<StructuredErrorInfo | null>(null);

  useEffect(() => {
    let active = true;
    void botsApi
      .listEnv(botId)
      .then((items) => {
        if (!active) return;
        setVars(items);
        setError(null);
      })
      .catch((err: unknown) => {
        if (active && err instanceof ApiClientError) {
          setError({
            message: err.message,
            explanation: err.explanation,
            traceback: err.traceback ?? undefined,
          });
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [botId]);

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (!canOperate) return;
    setError(null);
    setSubmitting(true);
    try {
      const saved = await botsApi.setEnv(botId, {
        key: keyInput.trim(),
        value: valueInput,
      });
      setVars((prev) => {
        const filtered = prev.filter((item) => item.key !== saved.key);
        return [...filtered, saved].sort((a, b) => a.key.localeCompare(b.key));
      });
      setRevealed((prev) => {
        const next = { ...prev };
        delete next[saved.key];
        return next;
      });
      setKeyInput('');
      setValueInput('');
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleRevealToggle = async (key: string) => {
    if (revealed[key] !== undefined) {
      setRevealed((prev) => {
        const next = { ...prev };
        delete next[key];
        return next;
      });
      return;
    }
    setError(null);
    try {
      const res = await botsApi.revealEnv(botId, key);
      setRevealed((prev) => ({ ...prev, [key]: res.value }));
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    }
  };

  const handleCopy = async (key: string) => {
    setError(null);
    try {
      const plaintext =
        revealed[key] !== undefined ? revealed[key] : (await botsApi.revealEnv(botId, key)).value;
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(plaintext);
      }
      setCopiedKey(key);
      window.setTimeout(() => {
        setCopiedKey((curr) => (curr === key ? null : curr));
      }, 2000);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    }
  };

  const handleDelete = async (key: string) => {
    setError(null);
    try {
      await botsApi.deleteEnv(botId, key);
      setVars((prev) => prev.filter((item) => item.key !== key));
      setRevealed((prev) => {
        const next = { ...prev };
        delete next[key];
        return next;
      });
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    }
  };

  return (
    <div className="space-y-5">
      <div className="rounded-xl border border-sky-200 dark:border-sky-900 bg-sky-50/60 dark:bg-sky-950/30 p-3.5 text-xs text-sky-950 dark:text-sky-100 flex items-start gap-2.5">
        <IconKey className="w-4 h-4 text-sky-700 dark:text-sky-400 shrink-0 mt-0.5" />
        <p className="leading-relaxed">
          Variables are encrypted at rest with AES-256-GCM bound to{' '}
          <code className="font-mono" translate="no">
            {botId.slice(0, 8)}:KEY
          </code>
          . Values remain masked by default; reveal and copy actions are recorded in the immutable audit log.
        </p>
      </div>

      {error ? <ErrorBanner error={error} onDismiss={() => setError(null)} /> : null}

      {canOperate ? (
        <form
          onSubmit={handleSave}
          className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3"
        >
          <h3 className="text-sm font-semibold">Add or Update Secret Key</h3>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label htmlFor="env-key-input" className="block text-xs font-medium mb-1">
                Variable Name
              </label>
              <input
                id="env-key-input"
                name="envKey"
                type="text"
                required
                autoComplete="off"
                spellCheck={false}
                value={keyInput}
                onChange={(e) => setKeyInput(e.target.value.toUpperCase())}
                placeholder="DISCORD_BOT_TOKEN…"
                className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
              />
            </div>
            <div>
              <label htmlFor="env-val-input" className="block text-xs font-medium mb-1">
                Secret Value
              </label>
              <input
                id="env-val-input"
                name="envValue"
                type="password"
                required
                autoComplete="new-password"
                value={valueInput}
                onChange={(e) => setValueInput(e.target.value)}
                placeholder="Paste secret value…"
                className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
              />
            </div>
          </div>
          <button
            type="submit"
            disabled={submitting}
            className="touch-target min-h-[40px] px-4 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
          >
            {submitting ? 'Encrypting & Saving…' : 'Encrypt & Save Secret'}
          </button>
        </form>
      ) : null}

      <div className="space-y-2.5">
        <h3 className="text-sm font-semibold">Stored Secrets ({vars.length})</h3>
        {loading ? (
          <p className="text-xs text-[var(--text-secondary)]">Loading encrypted environment variables…</p>
        ) : vars.length === 0 ? (
          <div className="rounded-xl border border-dashed border-[var(--border-hairline)] p-6 text-center text-xs text-[var(--text-secondary)]">
            No encrypted environment variables configured for this bot.
          </div>
        ) : (
          <div className="space-y-2">
            {vars.map((item) => {
              const plain = revealed[item.key];
              const isRevealed = plain !== undefined;
              return (
                <div
                  key={item.id}
                  className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs font-semibold truncate" translate="no">
                        {item.key}
                      </span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--bg-subtle)] text-[var(--text-secondary)] tabular-nums">
                        v{item.key_version}
                      </span>
                    </div>
                    <p
                      className="mt-1 font-mono text-xs text-[var(--text-secondary)] break-all"
                      translate="no"
                    >
                      {isRevealed ? plain : '••••••••••••'}
                      {!isRevealed && item.masked_value ? ` (${item.masked_value})` : ''}
                    </p>
                    <p className="mt-0.5 text-[11px] text-[var(--text-secondary)]">
                      Updated {formatDateTime(item.updated_at)}
                    </p>
                  </div>

                  {canOperate ? (
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() => void handleRevealToggle(item.key)}
                        className="touch-target min-h-[36px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium inline-flex items-center gap-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                      >
                        <IconEye className="w-3.5 h-3.5" />
                        <span>{isRevealed ? 'Hide' : 'Reveal'}</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleCopy(item.key)}
                        className="touch-target min-h-[36px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium inline-flex items-center gap-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                      >
                        <IconCopy className="w-3.5 h-3.5" />
                        <span>{copiedKey === item.key ? 'Copied' : 'Copy'}</span>
                      </button>
                      <button
                        type="button"
                        aria-label={`Delete ${item.key}`}
                        onClick={() => void handleDelete(item.key)}
                        className="touch-target min-w-[36px] min-h-[36px] inline-flex items-center justify-center rounded-lg border border-rose-200 dark:border-rose-800 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500"
                      >
                        <IconTrash className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
