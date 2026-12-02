import { useEffect, useState, type FormEvent } from 'react';
import { ApiClientError, auditApi, authApi } from '../api/client';
import type {
  AuditLogResponse,
  AuditVerifyResponse,
  TotpSetupResponse,
  UserRole,
  UserSummary,
} from '../types/api';
import { formatDateTime } from '../utils/format';
import { ConfirmDangerModal } from './ConfirmDangerModal';
import { ErrorBanner, type StructuredErrorInfo } from './ErrorBanner';
import { IconCheckCircle, IconKey, IconShield } from './Icons';
import { SlideDrawer } from './SlideDrawer';

interface SecurityAuditDrawerProps {
  open: boolean;
  user: UserSummary;
  onClose: () => void;
  onUserUpdated: (user: UserSummary) => void;
}

function normalizeSvgDataUri(raw: string | null): string | null {
  if (!raw) return null;
  if (raw.startsWith('data:image/svg+xml;utf8,<')) {
    const svgPart = raw.slice('data:image/svg+xml;utf8,'.length);
    return `data:image/svg+xml;utf8,${encodeURIComponent(svgPart)}`;
  }
  return raw;
}

export function SecurityAuditDrawer(props: SecurityAuditDrawerProps) {
  return (
    <SlideDrawer
      open={props.open}
      title="Security, RBAC & Audit Trail"
      subtitle="TOTP 2FA enrollment, role permissions, master key rotation, and hash-chained logs"
      onClose={props.onClose}
      widthClass="max-w-4xl"
    >
      {props.open ? <SecurityAuditBody {...props} /> : null}
    </SlideDrawer>
  );
}

function SecurityAuditBody({ user, onUserUpdated }: SecurityAuditDrawerProps) {
  const [tab, setTab] = useState<'totp' | 'rbac' | 'vault' | 'audit'>('totp');
  const [error, setError] = useState<StructuredErrorInfo | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [totpSetup, setTotpSetup] = useState<TotpSetupResponse | null>(null);
  const [totpCode, setTotpCode] = useState('');
  const [backupCodes, setBackupCodes] = useState<string[]>([]);
  const [disableCode, setDisableCode] = useState('');

  const [usersList, setUsersList] = useState<UserSummary[]>([]);
  const [newMasterKey, setNewMasterKey] = useState('');
  const [showRotateModal, setShowRotateModal] = useState(false);
  const [rotatingKey, setRotatingKey] = useState(false);
  const [rotateErr, setRotateErr] = useState<string | null>(null);

  const [auditLogs, setAuditLogs] = useState<AuditLogResponse[]>([]);
  const [auditActionFilter, setAuditActionFilter] = useState('');
  const [chainVerify, setChainVerify] = useState<AuditVerifyResponse | null>(null);

  const isAdmin = user.role === 'admin';

  useEffect(() => {
    let active = true;
    if (tab === 'audit') {
      void auditApi
        .listLogs({
          action: auditActionFilter.trim() || undefined,
          limit: 100,
        })
        .then((logs) => {
          if (active) setAuditLogs(logs);
        })
        .catch((err: unknown) => {
          if (active && err instanceof ApiClientError) {
            setError({
              message: err.message,
              explanation: err.explanation,
              traceback: err.traceback ?? undefined,
            });
          }
        });
    } else if (tab === 'rbac' && isAdmin) {
      void authApi
        .listUsers()
        .then((list) => {
          if (active) setUsersList(list);
        })
        .catch(() => {
          // Ignore if non-admin.
        });
    }
    return () => {
      active = false;
    };
  }, [tab, auditActionFilter, isAdmin]);

  const handleStartTotpSetup = async () => {
    setError(null);
    setNotice(null);
    try {
      const res = await authApi.setupTotp();
      setTotpSetup(res);
      setBackupCodes([]);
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

  const handleVerifyTotp = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const res = await authApi.verifyTotp(totpCode.trim());
      if (res.enabled) {
        setBackupCodes(res.backup_codes);
        setTotpSetup(null);
        setTotpCode('');
        onUserUpdated({ ...user, totp_enabled: true });
        setNotice('Two-factor authentication is now enabled. Store your backup codes safely.');
      }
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

  const handleDisableTotp = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      await authApi.disableTotp(disableCode.trim());
      setDisableCode('');
      setBackupCodes([]);
      onUserUpdated({ ...user, totp_enabled: false });
      setNotice('TOTP 2FA has been disabled for your account.');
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

  const handleRoleChange = async (targetUserId: string, role: UserRole) => {
    setError(null);
    setNotice(null);
    try {
      const updated = await authApi.updateUserRole(targetUserId, role);
      setUsersList((prev) => prev.map((u) => (u.id === updated.id ? updated : u)));
      if (updated.id === user.id) {
        onUserUpdated(updated);
      }
      setNotice(`Updated ${updated.username} role to ${updated.role}.`);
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

  const handleRotateMasterKey = async () => {
    setRotateErr(null);
    setRotatingKey(true);
    try {
      const res = await auditApi.rotateMasterKey({
        new_master_key: newMasterKey,
        confirm_phrase: 'ROTATE',
      });
      setShowRotateModal(false);
      setNewMasterKey('');
      setNotice(
        `Master key rotated to v${res.new_key_version}: ${res.rotated_env_vars} env vars, ${res.rotated_totp_secrets} TOTP seeds, ${res.rotated_webhooks} webhooks re-encrypted.`,
      );
    } catch (err) {
      if (err instanceof ApiClientError) {
        setRotateErr(`${err.message} — ${err.explanation}`);
      } else {
        setRotateErr('Master key rotation failed.');
      }
    } finally {
      setRotatingKey(false);
    }
  };

  const handleVerifyAuditChain = async () => {
    setError(null);
    try {
      const res = await auditApi.verifyChain();
      setChainVerify(res);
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

  const qrDataUri = normalizeSvgDataUri(totpSetup?.qr_svg_data_uri ?? null);

  return (
    <div className="space-y-5">
      <div
        role="tablist"
        aria-label="Security and audit sections"
        className="flex flex-wrap gap-1.5 p-1 rounded-xl bg-[var(--bg-subtle)] border border-[var(--border-hairline)]"
      >
        {(
          [
            ['totp', 'TOTP 2FA'],
            ['rbac', 'RBAC & Roles'],
            ['vault', 'Master Key Rotation'],
            ['audit', 'Immutable Audit Log'],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            onClick={() => setTab(id)}
            className={`touch-target min-h-[38px] px-3.5 rounded-lg text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
              tab === id
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {error ? <ErrorBanner error={error} onDismiss={() => setError(null)} /> : null}
      {notice ? (
        <div
          role="status"
          aria-live="polite"
          className="rounded-xl border border-emerald-300 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-950/60 px-4 py-2.5 text-xs font-medium text-emerald-900 dark:text-emerald-200"
        >
          {notice}
        </div>
      ) : null}

      {tab === 'totp' ? (
        <div className="space-y-4">
          <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <IconShield
                className={`w-5 h-5 ${
                  user.totp_enabled
                    ? 'text-emerald-600 dark:text-emerald-400'
                    : 'text-amber-600 dark:text-amber-400'
                }`}
              />
              <div>
                <p className="text-sm font-semibold">
                  TOTP Two-Factor Authentication:{' '}
                  <span>{user.totp_enabled ? 'Enabled' : 'Not Enabled'}</span>
                </p>
                <p className="text-xs text-[var(--text-secondary)]">
                  Protects sign-in with RFC 6238 authenticator codes and single-use recovery codes.
                </p>
              </div>
            </div>
            {!user.totp_enabled && !totpSetup ? (
              <button
                type="button"
                onClick={() => void handleStartTotpSetup()}
                className="touch-target min-h-[40px] px-4 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold"
              >
                Begin TOTP Setup
              </button>
            ) : null}
          </div>

          {totpSetup ? (
            <form
              onSubmit={handleVerifyTotp}
              className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-4"
            >
              <h3 className="text-sm font-semibold">Scan Authenticator QR Code</h3>
              <div className="flex flex-col sm:flex-row items-start gap-5">
                {qrDataUri ? (
                  <img
                    src={qrDataUri}
                    alt="Scan this QR code with your TOTP authenticator app"
                    width={176}
                    height={176}
                    className="rounded-lg border border-[var(--border-hairline)] bg-white p-2 shrink-0"
                  />
                ) : null}
                <div className="space-y-3 min-w-0 flex-1">
                  <div>
                    <p className="text-xs font-medium text-[var(--text-secondary)]">
                      Manual Base32 Secret
                    </p>
                    <code
                      translate="no"
                      className="mt-1 block px-3 py-2 rounded-lg bg-[var(--bg-surface)] border border-[var(--border-hairline)] font-mono text-xs break-all"
                    >
                      {totpSetup.secret}
                    </code>
                  </div>
                  <div>
                    <label htmlFor="totp-verify-input" className="block text-xs font-medium mb-1">
                      Enter 6-Digit Code to Activate
                    </label>
                    <input
                      id="totp-verify-input"
                      type="text"
                      required
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      spellCheck={false}
                      value={totpCode}
                      onChange={(e) => setTotpCode(e.target.value)}
                      placeholder="123456…"
                      className="w-full max-w-xs min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm"
                    />
                  </div>
                  <button
                    type="submit"
                    className="touch-target min-h-[40px] px-4 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-semibold"
                  >
                    Verify &amp; Enable 2FA
                  </button>
                </div>
              </div>
            </form>
          ) : null}

          {backupCodes.length > 0 ? (
            <div className="rounded-xl border border-amber-300 dark:border-amber-800 bg-amber-50/70 dark:bg-amber-950/40 p-4 space-y-2">
              <p className="text-xs font-semibold text-amber-950 dark:text-amber-100">
                Single-Use Recovery Backup Codes (save now — shown once)
              </p>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 font-mono text-xs" translate="no">
                {backupCodes.map((code) => (
                  <div
                    key={code}
                    className="px-2.5 py-1.5 rounded bg-[var(--bg-surface)] border border-amber-200 dark:border-amber-800 text-center"
                  >
                    {code}
                  </div>
                ))}
              </div>
            </div>
          ) : null}

          {user.totp_enabled ? (
            <form
              onSubmit={handleDisableTotp}
              className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3"
            >
              <h3 className="text-sm font-semibold">Disable TOTP 2FA</h3>
              <div className="flex flex-wrap items-end gap-3">
                <div>
                  <label htmlFor="totp-disable-code" className="block text-xs font-medium mb-1">
                    Current 6-Digit or Backup Code
                  </label>
                  <input
                    id="totp-disable-code"
                    type="text"
                    required
                    spellCheck={false}
                    value={disableCode}
                    onChange={(e) => setDisableCode(e.target.value)}
                    placeholder="123456…"
                    className="min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm"
                  />
                </div>
                <button
                  type="submit"
                  className="touch-target min-h-[40px] px-4 rounded-lg border border-rose-300 dark:border-rose-800 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950/60 text-xs font-semibold"
                >
                  Disable 2FA
                </button>
              </div>
            </form>
          ) : null}
        </div>
      ) : tab === 'rbac' ? (
        <div className="space-y-4">
          <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-1.5">
            <p className="text-sm font-semibold">
              Signed in as <span translate="no">{user.username}</span>{' '}
              <span className="ml-2 px-2 py-0.5 rounded-full bg-sky-100 dark:bg-sky-950 text-sky-800 dark:text-sky-200 text-xs uppercase font-mono">
                {user.role}
              </span>
            </p>
            <p className="text-xs text-[var(--text-secondary)] leading-relaxed">
              Roles enforce least privilege: <strong>Viewer</strong> inspects bots, logs, and metrics;{' '}
              <strong>Operator</strong> runs/controls bots, reveals secrets, and manages webhooks;{' '}
              <strong>Admin</strong> manages user roles, rotates the vault master key, and removes standby nodes.
            </p>
          </div>

          {isAdmin ? (
            <div className="space-y-2">
              <h3 className="text-sm font-semibold">User Access Roster ({usersList.length})</h3>
              {usersList.map((u) => (
                <div
                  key={u.id}
                  className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-4 py-3 flex flex-wrap items-center justify-between gap-3"
                >
                  <div>
                    <p className="text-xs font-semibold" translate="no">
                      {u.username}{' '}
                      {u.totp_enabled ? (
                        <span className="ml-1.5 text-[10px] text-emerald-700 dark:text-emerald-300 font-normal">
                          (2FA on)
                        </span>
                      ) : null}
                    </p>
                    <p className="text-[11px] text-[var(--text-secondary)]">
                      {u.email || 'No email'} · Created {formatDateTime(u.created_at)}
                    </p>
                  </div>
                  <select
                    aria-label={`Role for ${u.username}`}
                    value={u.role}
                    onChange={(e) => void handleRoleChange(u.id, e.target.value as UserRole)}
                    className="min-h-[36px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs font-medium"
                  >
                    <option value="viewer">viewer</option>
                    <option value="operator">operator</option>
                    <option value="admin">admin</option>
                  </select>
                </div>
              ))}
            </div>
          ) : null}
        </div>
      ) : tab === 'vault' ? (
        <div className="space-y-4">
          <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3">
            <div className="flex items-start gap-2.5">
              <IconKey className="w-5 h-5 text-sky-700 dark:text-sky-400 shrink-0 mt-0.5" />
              <div>
                <h3 className="text-sm font-semibold">AES-256-GCM Master Key Rotation</h3>
                <p className="mt-1 text-xs text-[var(--text-secondary)] leading-relaxed">
                  Re-encrypts every bot environment variable, TOTP seed, and webhook secret under a new 32+ character master key atomically.
                </p>
              </div>
            </div>

            {isAdmin ? (
              <div className="space-y-3 pt-1">
                <div>
                  <label htmlFor="new-master-key" className="block text-xs font-medium mb-1">
                    New Master Key (minimum 32 characters)
                  </label>
                  <input
                    id="new-master-key"
                    type="password"
                    autoComplete="new-password"
                    value={newMasterKey}
                    onChange={(e) => setNewMasterKey(e.target.value)}
                    placeholder="At least 32 high-entropy characters…"
                    className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-xs"
                  />
                </div>
                <button
                  type="button"
                  disabled={newMasterKey.length < 32}
                  onClick={() => {
                    setRotateErr(null);
                    setShowRotateModal(true);
                  }}
                  className="touch-target min-h-[40px] px-4 rounded-lg bg-rose-700 hover:bg-rose-800 text-white text-xs font-semibold disabled:opacity-45"
                >
                  Rotate Master Key
                </button>
              </div>
            ) : (
              <p className="text-xs text-[var(--text-secondary)]">
                Only administrators can rotate the vault master key.
              </p>
            )}
          </div>

          <ConfirmDangerModal
            open={showRotateModal}
            title="Confirm Master Key Rotation"
            description="All stored bot secrets, TOTP seeds, and webhook URLs will be atomically re-encrypted with the new master key. Persist the same key in your deployment secret manager."
            expectedPhrase="ROTATE"
            confirmLabel="Rotate Master Key"
            isSubmitting={rotatingKey}
            errorMessage={rotateErr}
            onCancel={() => setShowRotateModal(false)}
            onConfirm={handleRotateMasterKey}
          />
        </div>
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <input
              type="search"
              aria-label="Filter audit logs by action"
              value={auditActionFilter}
              onChange={(e) => setAuditActionFilter(e.target.value)}
              placeholder="Filter action (e.g. bot.started)…"
              className="min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-xs w-64"
            />
            <button
              type="button"
              onClick={() => void handleVerifyAuditChain()}
              className="touch-target min-h-[38px] px-3.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] hover:bg-[var(--bg-subtle)] text-xs font-semibold inline-flex items-center gap-1.5"
            >
              <IconCheckCircle className="w-4 h-4 text-emerald-600 dark:text-emerald-400" />
              <span>Verify Hash Chain Integrity</span>
            </button>
          </div>

          {chainVerify ? (
            <div
              className={`rounded-xl border p-3 text-xs font-medium ${
                chainVerify.valid
                  ? 'border-emerald-300 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-950/50 text-emerald-900 dark:text-emerald-200'
                  : 'border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/50 text-rose-900 dark:text-rose-200'
              }`}
            >
              {chainVerify.message} ({chainVerify.total_entries} entries checked)
            </div>
          ) : null}

          <div className="overflow-x-auto rounded-xl border border-[var(--border-hairline)]">
            <table className="w-full text-left text-xs">
              <thead className="bg-[var(--bg-subtle)] text-[var(--text-secondary)]">
                <tr>
                  <th className="px-3 py-2 font-semibold">#</th>
                  <th className="px-3 py-2 font-semibold">Timestamp</th>
                  <th className="px-3 py-2 font-semibold">Actor</th>
                  <th className="px-3 py-2 font-semibold">Action</th>
                  <th className="px-3 py-2 font-semibold">Resource</th>
                  <th className="px-3 py-2 font-semibold">Hash</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-hairline)] bg-[var(--bg-canvas)]">
                {auditLogs.map((entry) => (
                  <tr key={entry.id}>
                    <td className="px-3 py-2 font-mono tabular-nums">{entry.seq}</td>
                    <td className="px-3 py-2 whitespace-nowrap tabular-nums">
                      {formatDateTime(entry.created_at)}
                    </td>
                    <td className="px-3 py-2" translate="no">
                      {entry.actor_username}{' '}
                      <span className="text-[10px] text-[var(--text-secondary)]">
                        ({entry.actor_role})
                      </span>
                    </td>
                    <td className="px-3 py-2 font-mono" translate="no">
                      {entry.action}
                    </td>
                    <td className="px-3 py-2 font-mono text-[var(--text-secondary)]" translate="no">
                      {entry.resource_type}
                      {entry.resource_id ? `:${entry.resource_id.slice(0, 8)}` : ''}
                    </td>
                    <td className="px-3 py-2 font-mono text-[11px] text-[var(--text-secondary)]">
                      {entry.entry_hash.slice(0, 12)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
