import { useState, type FormEvent } from 'react';
import { ApiClientError, botsApi } from '../../api/client';
import type { BotResponse, NodeResponse } from '../../types/api';
import { ConfirmDangerModal } from '../ConfirmDangerModal';
import { ErrorBanner, type StructuredErrorInfo } from '../ErrorBanner';
import { IconPlay, IconRefresh, IconSkull, IconSquare, IconTrash } from '../Icons';
import { StatusBadge, normalizeBotStatus } from '../StatusBadge';
import type { PendingAction } from '../BotsOverviewSection';

interface BotControlTabProps {
  bot: BotResponse;
  nodes: NodeResponse[];
  canOperate: boolean;
  pendingAction?: PendingAction;
  onLifecycleAction: (bot: BotResponse, action: 'start' | 'stop' | 'restart') => void;
  onBotUpdated: (updated: BotResponse) => void;
  onBotDeleted: (botId: string) => void;
}

export function BotControlTab({
  bot,
  nodes,
  canOperate,
  pendingAction,
  onLifecycleAction,
  onBotUpdated,
  onBotDeleted,
}: BotControlTabProps) {
  const [runMode, setRunMode] = useState<'full' | 'cell_range'>(() =>
    bot.run_mode === 'cell_range' ? 'cell_range' : 'full',
  );
  const [startCell, setStartCell] = useState(() => String(bot.start_cell ?? 0));
  const [endCell, setEndCell] = useState(() => String(bot.end_cell ?? 0));
  const [runNodeId, setRunNodeId] = useState(() => bot.preferred_node_id ?? '');

  const [schedEnabled, setSchedEnabled] = useState(() => bot.schedule_enabled);
  const [schedKind, setSchedKind] = useState<'cron' | 'interval'>(() =>
    bot.schedule_cron ? 'cron' : 'interval',
  );
  const [cronExpr, setCronExpr] = useState(() => bot.schedule_cron ?? '*/5 * * * *');
  const [intervalSec, setIntervalSec] = useState(() =>
    String(bot.schedule_interval_seconds ?? 60),
  );

  const [restartPolicy, setRestartPolicy] = useState(() => bot.restart_policy || 'on-failure');
  const [maxRestarts, setMaxRestarts] = useState(() => String(bot.max_restarts));
  const [backoffBase, setBackoffBase] = useState(() => String(bot.backoff_base_seconds));
  const [backoffMax, setBackoffMax] = useState(() => String(bot.backoff_max_seconds));
  const [ramLimitMb, setRamLimitMb] = useState(() => String(bot.ram_limit_mb));
  const [cpuLimitPct, setCpuLimitPct] = useState(() => String(bot.cpu_limit_percent));
  const [preferredNodeId, setPreferredNodeId] = useState(() => bot.preferred_node_id ?? '');

  const [busyForm, setBusyForm] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<StructuredErrorInfo | null>(null);

  const [dangerAction, setDangerAction] = useState<'kill' | 'delete' | null>(null);
  const [dangerLoading, setDangerLoading] = useState(false);
  const [dangerError, setDangerError] = useState<string | null>(null);

  const canonical = normalizeBotStatus(bot.status);
  const isRunning = canonical === 'online' || canonical === 'starting' || canonical === 'degraded';

  const handleRunExecute = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusyForm('run');
    try {
      const startNum = Number.parseInt(startCell, 10) || 0;
      const endNum = Number.parseInt(endCell, 10) || 0;
      const updated =
        runMode === 'cell_range'
          ? await botsApi.runCells(bot.id, {
              run_mode: 'cell_range',
              start_cell: Math.max(0, startNum),
              end_cell: Math.max(startNum, endNum),
              node_id: runNodeId || null,
            })
          : await botsApi.start(bot.id, {
              run_mode: 'full',
              node_id: runNodeId || null,
            });
      onBotUpdated(updated);
      setNotice(
        runMode === 'cell_range'
          ? `Triggered cells ${startNum}–${Math.max(startNum, endNum)}.`
          : 'Triggered full notebook run.',
      );
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    } finally {
      setBusyForm(null);
    }
  };

  const handleSaveSchedule = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusyForm('schedule');
    try {
      const updated = await botsApi.updateSchedule(bot.id, {
        enabled: schedEnabled,
        cron: schedKind === 'cron' ? cronExpr.trim() : null,
        interval_seconds:
          schedKind === 'interval' ? Math.max(5, Number.parseInt(intervalSec, 10) || 60) : null,
        run_mode: runMode,
        start_cell: runMode === 'cell_range' ? Number.parseInt(startCell, 10) || 0 : null,
        end_cell: runMode === 'cell_range' ? Number.parseInt(endCell, 10) || 0 : null,
      });
      onBotUpdated(updated);
      setNotice(schedEnabled ? 'Schedule saved and active.' : 'Schedule disabled.');
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    } finally {
      setBusyForm(null);
    }
  };

  const handleSavePolicy = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusyForm('policy');
    try {
      const updated = await botsApi.updatePolicy(bot.id, {
        restart_policy: restartPolicy as 'always' | 'on-failure' | 'never',
        max_restarts: Math.max(0, Number.parseInt(maxRestarts, 10) || 0),
        backoff_base_seconds: Math.max(0.2, Number.parseFloat(backoffBase) || 1),
        backoff_max_seconds: Math.max(1, Number.parseFloat(backoffMax) || 60),
        ram_limit_mb: Math.max(64, Number.parseInt(ramLimitMb, 10) || 512),
        cpu_limit_percent: Math.max(10, Number.parseInt(cpuLimitPct, 10) || 100),
        preferred_node_id: preferredNodeId || null,
      });
      onBotUpdated(updated);
      setNotice('Restart backoff and resource limits updated.');
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    } finally {
      setBusyForm(null);
    }
  };

  const handleDangerConfirm = async () => {
    if (!dangerAction) return;
    setDangerError(null);
    setDangerLoading(true);
    try {
      if (dangerAction === 'kill') {
        const updated = await botsApi.kill(bot.id);
        onBotUpdated(updated);
        setNotice('Process force-killed cleanly (SIGKILL).');
      } else {
        await botsApi.delete(bot.id);
        onBotDeleted(bot.id);
      }
      setDangerAction(null);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setDangerError(`${err.message} — ${err.explanation}`);
      } else {
        setDangerError('Action failed unexpectedly.');
      }
    } finally {
      setDangerLoading(false);
    }
  };

  return (
    <div className="space-y-6">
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

      {/* Lifecycle Strip */}
      <section className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <StatusBadge status={bot.status} />
            <span className="text-xs text-[var(--text-secondary)] tabular-nums">
              PID {bot.pid ?? '—'} · Restarts {bot.restart_count}/{bot.max_restarts} · Venv{' '}
              {bot.venv_status}
            </span>
          </div>
        </div>

        {canOperate ? (
          <div className="flex flex-wrap items-center gap-2">
            {!isRunning ? (
              <button
                type="button"
                disabled={Boolean(pendingAction)}
                onClick={() => onLifecycleAction(bot, 'start')}
                className="touch-target min-h-[40px] px-4 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-semibold inline-flex items-center gap-1.5 disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500"
              >
                <IconPlay className="w-4 h-4" />
                <span>{pendingAction === 'starting' ? 'Starting…' : 'Start Bot'}</span>
              </button>
            ) : (
              <button
                type="button"
                disabled={Boolean(pendingAction)}
                onClick={() => onLifecycleAction(bot, 'stop')}
                className="touch-target min-h-[40px] px-4 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-semibold inline-flex items-center gap-1.5 disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
              >
                <IconSquare className="w-4 h-4" />
                <span>{pendingAction === 'stopping' ? 'Stopping…' : 'Graceful Stop'}</span>
              </button>
            )}
            <button
              type="button"
              disabled={Boolean(pendingAction)}
              onClick={() => onLifecycleAction(bot, 'restart')}
              className="touch-target min-h-[40px] px-4 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-semibold inline-flex items-center gap-1.5 disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            >
              <IconRefresh className="w-4 h-4" />
              <span>{pendingAction === 'restarting' ? 'Restarting…' : 'Restart'}</span>
            </button>
            <button
              type="button"
              onClick={() => {
                setDangerError(null);
                setDangerAction('kill');
              }}
              className="touch-target min-h-[40px] px-4 rounded-lg border border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/60 text-rose-800 dark:text-rose-200 hover:bg-rose-100 dark:hover:bg-rose-900/60 text-xs font-semibold inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500"
            >
              <IconSkull className="w-4 h-4" />
              <span>Force Kill</span>
            </button>
          </div>
        ) : (
          <p className="text-xs text-[var(--text-secondary)]">
            Viewer role is read-only. Ask an Admin to grant Operator privileges for lifecycle controls.
          </p>
        )}
      </section>

      {/* Run Full vs Cell-Range */}
      <form
        onSubmit={handleRunExecute}
        className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3"
      >
        <h3 className="text-sm font-semibold">Execution Scope (Full vs Cell-Range)</h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <label htmlFor="ctrl-run-mode" className="block text-xs font-medium mb-1">
              Run Mode
            </label>
            <select
              id="ctrl-run-mode"
              disabled={!canOperate}
              value={runMode}
              onChange={(e) => setRunMode(e.target.value as 'full' | 'cell_range')}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-sm text-[var(--text-primary)]"
            >
              <option value="full">Full Notebook (all code cells)</option>
              <option value="cell_range">Cell Range (start_cell .. end_cell)</option>
            </select>
          </div>
          <div>
            <label htmlFor="ctrl-run-node" className="block text-xs font-medium mb-1">
              Target Execution Node
            </label>
            <select
              id="ctrl-run-node"
              disabled={!canOperate}
              value={runNodeId}
              onChange={(e) => setRunNodeId(e.target.value)}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-sm text-[var(--text-primary)]"
            >
              <option value="">Auto-assign healthiest node</option>
              {nodes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.name} ({n.status})
                </option>
              ))}
            </select>
          </div>
        </div>

        {runMode === 'cell_range' ? (
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label htmlFor="ctrl-start-cell" className="block text-xs font-medium mb-1">
                start_cell (0-indexed)
              </label>
              <input
                id="ctrl-start-cell"
                type="number"
                min={0}
                disabled={!canOperate}
                value={startCell}
                onChange={(e) => setStartCell(e.target.value)}
                className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm tabular-nums"
              />
            </div>
            <div>
              <label htmlFor="ctrl-end-cell" className="block text-xs font-medium mb-1">
                end_cell (inclusive)
              </label>
              <input
                id="ctrl-end-cell"
                type="number"
                min={0}
                disabled={!canOperate}
                value={endCell}
                onChange={(e) => setEndCell(e.target.value)}
                className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm tabular-nums"
              />
            </div>
          </div>
        ) : null}

        {canOperate ? (
          <button
            type="submit"
            disabled={busyForm === 'run'}
            className="touch-target min-h-[40px] px-4 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
          >
            {busyForm === 'run'
              ? 'Launching…'
              : runMode === 'cell_range'
                ? 'Execute Cell Range'
                : 'Run Full Notebook'}
          </button>
        ) : null}
      </form>

      {/* Cron / Interval Scheduler */}
      <form
        onSubmit={handleSaveSchedule}
        className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3"
      >
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">Cron &amp; Interval Schedule</h3>
          <label className="inline-flex items-center gap-2 text-xs font-medium cursor-pointer select-none">
            <input
              type="checkbox"
              disabled={!canOperate}
              checked={schedEnabled}
              onChange={(e) => setSchedEnabled(e.target.checked)}
              className="w-4 h-4 rounded border-[var(--border-hairline)] accent-sky-700"
            />
            <span>Schedule Enabled</span>
          </label>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <label htmlFor="sched-kind" className="block text-xs font-medium mb-1">
              Trigger Type
            </label>
            <select
              id="sched-kind"
              disabled={!canOperate}
              value={schedKind}
              onChange={(e) => setSchedKind(e.target.value as 'cron' | 'interval')}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-sm text-[var(--text-primary)]"
            >
              <option value="cron">5-field Cron Expression</option>
              <option value="interval">Fixed Interval (seconds)</option>
            </select>
          </div>
          {schedKind === 'cron' ? (
            <div>
              <label htmlFor="sched-cron" className="block text-xs font-medium mb-1">
                Cron Expression
              </label>
              <input
                id="sched-cron"
                type="text"
                autoComplete="off"
                spellCheck={false}
                disabled={!canOperate}
                value={cronExpr}
                onChange={(e) => setCronExpr(e.target.value)}
                placeholder="*/5 * * * *…"
                className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm"
              />
            </div>
          ) : (
            <div>
              <label htmlFor="sched-interval" className="block text-xs font-medium mb-1">
                Interval (seconds, min 5)
              </label>
              <input
                id="sched-interval"
                type="number"
                min={5}
                disabled={!canOperate}
                value={intervalSec}
                onChange={(e) => setIntervalSec(e.target.value)}
                className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm tabular-nums"
              />
            </div>
          )}
        </div>

        {canOperate ? (
          <button
            type="submit"
            disabled={busyForm === 'schedule'}
            className="touch-target min-h-[40px] px-4 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-semibold disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          >
            {busyForm === 'schedule' ? 'Saving Schedule…' : 'Save Schedule'}
          </button>
        ) : null}
      </form>

      {/* Restart Backoff Policy & Limits */}
      <form
        onSubmit={handleSavePolicy}
        className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3"
      >
        <h3 className="text-sm font-semibold">Restart Backoff Policy &amp; Sandbox Caps</h3>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <div>
            <label htmlFor="pol-restart" className="block text-xs font-medium mb-1">
              Restart Policy
            </label>
            <select
              id="pol-restart"
              disabled={!canOperate}
              value={restartPolicy}
              onChange={(e) => setRestartPolicy(e.target.value)}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-sm text-[var(--text-primary)]"
            >
              <option value="on-failure">on-failure</option>
              <option value="always">always</option>
              <option value="never">never</option>
            </select>
          </div>
          <div>
            <label htmlFor="pol-max-restarts" className="block text-xs font-medium mb-1">
              Max Restarts
            </label>
            <input
              id="pol-max-restarts"
              type="number"
              min={0}
              max={100}
              disabled={!canOperate}
              value={maxRestarts}
              onChange={(e) => setMaxRestarts(e.target.value)}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="pol-pref-node" className="block text-xs font-medium mb-1">
              Preferred Node
            </label>
            <select
              id="pol-pref-node"
              disabled={!canOperate}
              value={preferredNodeId}
              onChange={(e) => setPreferredNodeId(e.target.value)}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-sm text-[var(--text-primary)]"
            >
              <option value="">Auto</option>
              {nodes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="pol-base-sec" className="block text-xs font-medium mb-1">
              Backoff Base (s)
            </label>
            <input
              id="pol-base-sec"
              type="number"
              step="0.1"
              min={0.2}
              disabled={!canOperate}
              value={backoffBase}
              onChange={(e) => setBackoffBase(e.target.value)}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="pol-max-sec" className="block text-xs font-medium mb-1">
              Backoff Max (s)
            </label>
            <input
              id="pol-max-sec"
              type="number"
              step="1"
              min={1}
              disabled={!canOperate}
              value={backoffMax}
              onChange={(e) => setBackoffMax(e.target.value)}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="pol-ram-mb" className="block text-xs font-medium mb-1">
              RAM Limit (MB)
            </label>
            <input
              id="pol-ram-mb"
              type="number"
              min={64}
              disabled={!canOperate}
              value={ramLimitMb}
              onChange={(e) => setRamLimitMb(e.target.value)}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="pol-cpu-pct" className="block text-xs font-medium mb-1">
              CPU Limit (%)
            </label>
            <input
              id="pol-cpu-pct"
              type="number"
              min={10}
              disabled={!canOperate}
              value={cpuLimitPct}
              onChange={(e) => setCpuLimitPct(e.target.value)}
              className="w-full min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-sm tabular-nums"
            />
          </div>
        </div>

        {canOperate ? (
          <button
            type="submit"
            disabled={busyForm === 'policy'}
            className="touch-target min-h-[40px] px-4 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-semibold disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          >
            {busyForm === 'policy' ? 'Updating Policy…' : 'Save Policy & Limits'}
          </button>
        ) : null}
      </form>

      {/* Danger Zone (Poka-Yoke) */}
      {canOperate ? (
        <section className="rounded-xl border border-rose-300 dark:border-rose-900 bg-rose-50/40 dark:bg-rose-950/20 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-rose-900 dark:text-rose-200">
              Delete Bot &amp; Workspace
            </h3>
            <p className="text-xs text-rose-800/80 dark:text-rose-300/80">
              Stops running processes and permanently removes encrypted env vars, versions, and logs.
            </p>
          </div>
          <button
            type="button"
            onClick={() => {
              setDangerError(null);
              setDangerAction('delete');
            }}
            className="touch-target min-h-[40px] px-4 rounded-lg bg-rose-700 hover:bg-rose-800 text-white text-xs font-semibold inline-flex items-center gap-1.5 shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500"
          >
            <IconTrash className="w-4 h-4" />
            <span>Delete Bot</span>
          </button>
        </section>
      ) : null}

      <ConfirmDangerModal
        open={dangerAction !== null}
        title={dangerAction === 'kill' ? 'Force Kill Bot Process' : 'Delete Bot Permanently'}
        description={
          dangerAction === 'kill'
            ? `Sending SIGKILL immediately terminates '${bot.name}' without graceful cleanup.`
            : `This permanently deletes '${bot.name}', its notebook versions, encrypted environment secrets, and console logs.`
        }
        expectedPhrase={bot.name}
        confirmLabel={dangerAction === 'kill' ? 'Force Kill Process' : 'Delete Bot'}
        isSubmitting={dangerLoading}
        errorMessage={dangerError}
        onCancel={() => setDangerAction(null)}
        onConfirm={handleDangerConfirm}
      />
    </div>
  );
}
