import { IconAlertTriangle, IconCheckCircle, IconServer } from './Icons';
import { formatUptime } from '../utils/format';

interface OverviewKpisProps {
  onlineBots: number;
  totalBots: number;
  avgUptime24h: number | null;
  healthyNodes: number;
  totalNodes: number;
  attentionCount: number;
}

export function OverviewKpis({
  onlineBots,
  totalBots,
  avgUptime24h,
  healthyNodes,
  totalNodes,
  attentionCount,
}: OverviewKpisProps) {
  return (
    <section
      aria-label="Fleet summary metrics"
      className="grid grid-cols-2 lg:grid-cols-4 gap-3"
    >
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-4 py-3.5">
        <div className="flex items-center justify-between text-xs font-medium text-[var(--text-secondary)]">
          <span>Bots Online</span>
          <IconCheckCircle className="w-4 h-4 text-emerald-600 dark:text-emerald-400" />
        </div>
        <p className="mt-1.5 text-2xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums">
          {onlineBots}
          <span className="text-sm font-normal text-[var(--text-secondary)]">
            {' / '}
            {totalBots}
          </span>
        </p>
      </div>

      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-4 py-3.5">
        <div className="flex items-center justify-between text-xs font-medium text-[var(--text-secondary)]">
          <span>24h Fleet Uptime</span>
          <span className="text-[11px] font-mono text-[var(--accent-primary)]">SLA</span>
        </div>
        <p className="mt-1.5 text-2xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums">
          {formatUptime(avgUptime24h)}
        </p>
      </div>

      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-4 py-3.5">
        <div className="flex items-center justify-between text-xs font-medium text-[var(--text-secondary)]">
          <span>Worker Nodes Healthy</span>
          <IconServer className="w-4 h-4 text-sky-600 dark:text-sky-400" />
        </div>
        <p className="mt-1.5 text-2xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums">
          {healthyNodes}
          <span className="text-sm font-normal text-[var(--text-secondary)]">
            {' / '}
            {totalNodes}
          </span>
        </p>
      </div>

      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-4 py-3.5">
        <div className="flex items-center justify-between text-xs font-medium text-[var(--text-secondary)]">
          <span>Needs Attention</span>
          <IconAlertTriangle
            className={`w-4 h-4 ${
              attentionCount > 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-emerald-600 dark:text-emerald-400'
            }`}
          />
        </div>
        <p
          className={`mt-1.5 text-2xl font-semibold tracking-tight tabular-nums ${
            attentionCount > 0
              ? 'text-rose-700 dark:text-rose-300'
              : 'text-[var(--text-primary)]'
          }`}
        >
          {attentionCount}
        </p>
      </div>
    </section>
  );
}
