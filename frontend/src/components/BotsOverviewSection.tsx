import { useDeferredValue, useMemo, useState } from 'react';
import type { BotResponse, NodeResponse } from '../types/api';
import {
  formatMb,
  formatPercent,
  formatRelativeAge,
  formatUptime,
} from '../utils/format';
import type { BotDrawerTab } from '../utils/urlState';
import {
  IconAlertTriangle,
  IconPlay,
  IconRefresh,
  IconSearch,
  IconSquare,
  IconTerminal,
  IconUpload,
} from './Icons';
import { StatusBadge, normalizeBotStatus } from './StatusBadge';

export type PendingAction = 'starting' | 'stopping' | 'restarting' | 'killing';

interface BotsOverviewSectionProps {
  bots: BotResponse[];
  nodes: NodeResponse[];
  searchQuery: string;
  onSearchChange: (q: string) => void;
  pendingActions: Record<string, PendingAction | undefined>;
  canOperate: boolean;
  onLifecycleAction: (bot: BotResponse, action: 'start' | 'stop' | 'restart') => void;
  onOpenBotDrawer: (botId: string, tab: BotDrawerTab) => void;
  onOpenImport: () => void;
}

type FilterKey = 'all' | 'online' | 'degraded' | 'crashed' | 'stopped';

export function BotsOverviewSection({
  bots,
  nodes,
  searchQuery,
  onSearchChange,
  pendingActions,
  canOperate,
  onLifecycleAction,
  onOpenBotDrawer,
  onOpenImport,
}: BotsOverviewSectionProps) {
  const [statusFilter, setStatusFilter] = useState<FilterKey>('all');
  const deferredSearch = useDeferredValue(searchQuery);

  const nodeNames = useMemo(() => {
    const map = new Map<string, string>();
    for (const node of nodes) {
      map.set(node.id, node.name);
    }
    return map;
  }, [nodes]);

  const filteredBots = useMemo(() => {
    const q = deferredSearch.trim().toLowerCase();
    return bots.filter((bot) => {
      if (statusFilter !== 'all' && normalizeBotStatus(bot.status) !== statusFilter) {
        return false;
      }
      if (!q) return true;
      return (
        bot.name.toLowerCase().includes(q) ||
        bot.description.toLowerCase().includes(q) ||
        bot.status.toLowerCase().includes(q)
      );
    });
  }, [bots, deferredSearch, statusFilter]);

  return (
    <section
      aria-labelledby="bots-overview-heading"
      className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5"
    >
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
        <div>
          <h2 id="bots-overview-heading" className="text-base font-semibold text-balance">
            Are My Bots Up?
          </h2>
          <p className="text-xs text-[var(--text-secondary)]">
            Live process health, 24h/7d/30d uptime SLAs, and primary lifecycle controls
          </p>
        </div>
        {canOperate ? (
          <button
            type="button"
            onClick={onOpenImport}
            className="touch-target min-h-[40px] px-4 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold inline-flex items-center justify-center gap-2 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 focus-visible:ring-offset-2 shrink-0"
          >
            <IconUpload className="w-4 h-4" />
            <span>Import Notebook Bot</span>
          </button>
        ) : null}
      </div>

      <div className="flex flex-col md:flex-row md:items-center gap-3 mb-4">
        <div className="relative flex-1 min-w-0">
          <label htmlFor="bot-search-input" className="sr-only">
            Filter bots by name or status
          </label>
          <IconSearch className="w-4 h-4 text-[var(--text-secondary)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
          <input
            id="bot-search-input"
            name="botSearch"
            type="search"
            autoComplete="off"
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Filter bots by name or description…"
            className="w-full min-h-[40px] pl-9 pr-3 py-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          />
        </div>

        <div
          role="group"
          aria-label="Filter bots by status"
          className="flex flex-wrap items-center gap-1.5"
        >
          {(['all', 'online', 'degraded', 'crashed', 'stopped'] as const).map((key) => {
            const active = statusFilter === key;
            const label =
              key === 'all'
                ? 'All'
                : key === 'online'
                  ? 'Online'
                  : key === 'degraded'
                    ? 'Degraded'
                    : key === 'crashed'
                      ? 'Crashed'
                      : 'Stopped';
            return (
              <button
                key={key}
                type="button"
                aria-pressed={active}
                onClick={() => setStatusFilter(key)}
                className={`touch-target min-h-[36px] px-3 rounded-lg border text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
                  active
                    ? 'bg-sky-700 text-white border-sky-700'
                    : 'bg-[var(--bg-canvas)] text-[var(--text-secondary)] border-[var(--border-hairline)] hover:text-[var(--text-primary)]'
                }`}
              >
                {label}
              </button>
            );
          })}
        </div>
      </div>

      {bots.length === 0 ? (
        <div className="rounded-xl border border-dashed border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-6 py-10 text-center">
          <p className="text-sm font-semibold text-[var(--text-primary)]">
            No notebook bots deployed yet
          </p>
          <p className="mt-1 text-xs text-[var(--text-secondary)] max-w-md mx-auto">
            Upload a `.ipynb` notebook or import from a Git repository to run it inside an isolated worker sandbox.
          </p>
          {canOperate ? (
            <button
              type="button"
              onClick={onOpenImport}
              className="mt-4 touch-target min-h-[42px] px-5 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold inline-flex items-center gap-2 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
            >
              <IconUpload className="w-4 h-4" />
              <span>Upload Your First .ipynb Bot</span>
            </button>
          ) : null}
        </div>
      ) : filteredBots.length === 0 ? (
        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-5 py-8 text-center">
          <p className="text-sm font-medium text-[var(--text-primary)]">
            No bots match the current filter
          </p>
          <button
            type="button"
            onClick={() => {
              onSearchChange('');
              setStatusFilter('all');
            }}
            className="mt-3 touch-target min-h-[36px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs font-medium hover:bg-[var(--bg-subtle)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          >
            Reset Filters
          </button>
        </div>
      ) : (
        <div className="space-y-3">
          {filteredBots.map((bot) => {
            const pending = pendingActions[bot.id];
            const effectiveStatus =
              pending === 'starting' || pending === 'restarting'
                ? 'Starting'
                : pending === 'stopping' || pending === 'killing'
                  ? 'Degraded/Restarting'
                  : bot.status;
            const labelOverride =
              pending === 'starting'
                ? 'Starting…'
                : pending === 'stopping'
                  ? 'Stopping…'
                  : pending === 'restarting'
                    ? 'Restarting…'
                    : pending === 'killing'
                      ? 'Killing…'
                      : undefined;

            const canonical = normalizeBotStatus(effectiveStatus);
            const isRunning =
              canonical === 'online' || canonical === 'starting' || canonical === 'degraded';
            const assignedName = bot.assigned_node_id
              ? (nodeNames.get(bot.assigned_node_id) ?? bot.assigned_node_id.slice(0, 8))
              : 'Unassigned';

            return (
              <article
                key={bot.id}
                className="content-auto-row rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)]/70 p-4 transition-colors hover:border-sky-500/50"
              >
                <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <h3
                        className="text-sm font-semibold text-[var(--text-primary)] truncate"
                        translate="no"
                      >
                        {bot.name}
                      </h3>
                      <StatusBadge status={effectiveStatus} labelOverride={labelOverride} />
                      {bot.ast_warning_count > 0 ? (
                        <button
                          type="button"
                          onClick={() => onOpenBotDrawer(bot.id, 'notebook')}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border border-amber-300 dark:border-amber-700 bg-amber-50 dark:bg-amber-950/60 text-amber-900 dark:text-amber-300 text-[11px] font-medium hover:bg-amber-100 dark:hover:bg-amber-900/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-500"
                        >
                          <IconAlertTriangle className="w-3 h-3" />
                          <span>
                            {bot.ast_warning_count} AST {bot.ast_warning_count === 1 ? 'warn' : 'warns'}
                          </span>
                        </button>
                      ) : null}
                      {bot.schedule_enabled ? (
                        <span className="px-2 py-0.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[11px] font-mono text-[var(--text-secondary)]">
                          {bot.schedule_cron
                            ? `cron ${bot.schedule_cron}`
                            : `every ${bot.schedule_interval_seconds ?? 60}s`}
                        </span>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-[var(--text-secondary)] tabular-nums">
                      <span>
                        Node:{' '}
                        <strong className="font-medium text-[var(--text-primary)]" translate="no">
                          {assignedName}
                        </strong>
                      </span>
                      <span>
                        Mode:{' '}
                        <strong className="font-medium text-[var(--text-primary)]">
                          {bot.run_mode === 'cell_range'
                            ? `Cells ${bot.start_cell ?? 0}–${bot.end_cell ?? 0}`
                            : 'Full Notebook'}
                        </strong>
                      </span>
                      <span>
                        CPU{' '}
                        <strong className="font-medium text-[var(--text-primary)]">
                          {formatPercent(bot.cpu_percent)}
                        </strong>
                      </span>
                      <span>
                        RAM{' '}
                        <strong className="font-medium text-[var(--text-primary)]">
                          {formatMb(bot.ram_mb)}
                        </strong>
                      </span>
                      <span>
                        Heartbeat{' '}
                        <strong className="font-medium text-[var(--text-primary)]">
                          {formatRelativeAge(bot.last_heartbeat_at)}
                        </strong>
                      </span>
                    </div>

                    {bot.uptime ? (
                      <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--text-secondary)] tabular-nums">
                        <span>
                          24h{' '}
                          <strong className="text-[var(--text-primary)]">
                            {formatUptime(bot.uptime.uptime_24h)}
                          </strong>
                        </span>
                        <span>
                          7d{' '}
                          <strong className="text-[var(--text-primary)]">
                            {formatUptime(bot.uptime.uptime_7d)}
                          </strong>
                        </span>
                        <span>
                          30d{' '}
                          <strong className="text-[var(--text-primary)]">
                            {formatUptime(bot.uptime.uptime_30d)}
                          </strong>
                        </span>
                      </div>
                    ) : null}

                    {(canonical === 'crashed' || canonical === 'degraded') &&
                    (bot.last_error_explanation || bot.last_error) ? (
                      <p className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50/70 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-900/70 rounded-lg px-2.5 py-1.5 break-words">
                        {bot.last_error_explanation || bot.last_error}
                      </p>
                    ) : null}
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {canOperate ? (
                      <>
                        {!isRunning ? (
                          <button
                            type="button"
                            disabled={Boolean(pending)}
                            onClick={() => onLifecycleAction(bot, 'start')}
                            className="touch-target min-h-[40px] px-3.5 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-semibold inline-flex items-center gap-1.5 disabled:opacity-55 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500"
                          >
                            <IconPlay className="w-3.5 h-3.5" />
                            <span>{pending === 'starting' ? 'Starting…' : 'Start'}</span>
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={Boolean(pending)}
                            onClick={() => onLifecycleAction(bot, 'stop')}
                            className="touch-target min-h-[40px] px-3.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-[var(--text-primary)] text-xs font-semibold inline-flex items-center gap-1.5 disabled:opacity-55 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                          >
                            <IconSquare className="w-3.5 h-3.5" />
                            <span>{pending === 'stopping' ? 'Stopping…' : 'Stop'}</span>
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={Boolean(pending)}
                          onClick={() => onLifecycleAction(bot, 'restart')}
                          className="touch-target min-h-[40px] px-3.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-[var(--text-primary)] text-xs font-semibold inline-flex items-center gap-1.5 disabled:opacity-55 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                        >
                          <IconRefresh className="w-3.5 h-3.5" />
                          <span>{pending === 'restarting' ? 'Restarting…' : 'Restart'}</span>
                        </button>
                      </>
                    ) : null}

                    <button
                      type="button"
                      onClick={() => onOpenBotDrawer(bot.id, 'console')}
                      className="touch-target min-h-[40px] px-3.5 rounded-lg border border-sky-300 dark:border-sky-800 bg-sky-50/70 dark:bg-sky-950/50 text-sky-900 dark:text-sky-200 hover:bg-sky-100 dark:hover:bg-sky-900/60 text-xs font-semibold inline-flex items-center gap-1.5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                    >
                      <IconTerminal className="w-3.5 h-3.5" />
                      <span>Console &amp; Control</span>
                    </button>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
