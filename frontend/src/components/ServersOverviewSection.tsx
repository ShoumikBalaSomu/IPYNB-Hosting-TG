import type { NodeResponse } from '../types/api';
import {
  formatBytes,
  formatMb,
  formatPercent,
  formatRelativeAge,
} from '../utils/format';
import { IconServer } from './Icons';
import { Sparkline } from './Sparkline';
import { StatusBadge } from './StatusBadge';

interface ServersOverviewSectionProps {
  nodes: NodeResponse[];
  nodeHistory: Record<string, number[]>;
  onOpenFederation: () => void;
}

export function ServersOverviewSection({
  nodes,
  nodeHistory,
  onOpenFederation,
}: ServersOverviewSectionProps) {
  return (
    <section
      aria-labelledby="servers-overview-heading"
      className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5"
    >
      <div className="flex items-center justify-between gap-3 mb-4">
        <div>
          <h2 id="servers-overview-heading" className="text-base font-semibold text-balance">
            How Healthy Are My Servers?
          </h2>
          <p className="text-xs text-[var(--text-secondary)]">
            Control plane &amp; federated worker telemetry, I/O, and heartbeats
          </p>
        </div>
        <button
          type="button"
          onClick={onOpenFederation}
          className="touch-target min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] hover:bg-[var(--bg-subtle)] text-xs font-medium text-[var(--text-primary)] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 shrink-0"
        >
          Nodes &amp; Alerts
        </button>
      </div>

      {nodes.length === 0 ? (
        <div className="rounded-xl border border-dashed border-[var(--border-hairline)] p-6 text-center text-xs text-[var(--text-secondary)]">
          Waiting for initial host telemetry sample…
        </div>
      ) : (
        <div className="space-y-3">
          {nodes.map((node) => {
            const history = nodeHistory[node.id] ?? [node.cpu_percent, node.cpu_percent];
            return (
              <article
                key={node.id}
                className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)]/70 p-4 space-y-3"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <div className="w-8 h-8 rounded-lg bg-[var(--bg-subtle)] border border-[var(--border-hairline)] flex items-center justify-center text-[var(--accent-primary)] shrink-0">
                      <IconServer className="w-4 h-4" />
                    </div>
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <h3 className="text-sm font-semibold truncate" translate="no">
                          {node.name}
                        </h3>
                        {node.is_primary ? (
                          <span className="px-1.5 py-0.5 rounded bg-sky-100 dark:bg-sky-950 text-sky-800 dark:text-sky-300 text-[10px] font-semibold">
                            Primary
                          </span>
                        ) : null}
                      </div>
                      <p className="text-[11px] text-[var(--text-secondary)] truncate" translate="no">
                        {node.provider} · {node.region} · {node.active_bots}/{node.max_bots} bots
                      </p>
                    </div>
                  </div>
                  <StatusBadge status={node.status} />
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs tabular-nums">
                  <div className="rounded-lg bg-[var(--bg-surface)] border border-[var(--border-hairline)] px-2.5 py-2">
                    <span className="block text-[11px] text-[var(--text-secondary)]">CPU</span>
                    <strong className="font-semibold text-[var(--text-primary)]">
                      {formatPercent(node.cpu_percent)}
                    </strong>
                  </div>
                  <div className="rounded-lg bg-[var(--bg-surface)] border border-[var(--border-hairline)] px-2.5 py-2">
                    <span className="block text-[11px] text-[var(--text-secondary)]">RAM</span>
                    <strong className="font-semibold text-[var(--text-primary)]">
                      {formatPercent(node.ram_percent)}
                    </strong>
                    <span className="block text-[10px] text-[var(--text-secondary)]">
                      {formatMb(node.ram_used_mb)} / {formatMb(node.ram_total_mb)}
                    </span>
                  </div>
                  <div className="rounded-lg bg-[var(--bg-surface)] border border-[var(--border-hairline)] px-2.5 py-2 col-span-2 sm:col-span-1">
                    <span className="block text-[11px] text-[var(--text-secondary)]">Disk</span>
                    <strong className="font-semibold text-[var(--text-primary)]">
                      {formatPercent(node.disk_percent)}
                    </strong>
                  </div>
                </div>

                <div className="flex items-center justify-between gap-4 text-[11px] text-[var(--text-secondary)] tabular-nums">
                  <span className="truncate">
                    Disk R/W: {formatBytes(node.disk_read_bytes)} / {formatBytes(node.disk_write_bytes)}
                  </span>
                  <span className="truncate">
                    Net RX/TX: {formatBytes(node.net_recv_bytes)} / {formatBytes(node.net_sent_bytes)}
                  </span>
                </div>

                <div>
                  <div className="flex items-center justify-between text-[11px] text-[var(--text-secondary)] mb-1 tabular-nums">
                    <span>CPU Trend</span>
                    <span>Heartbeat {formatRelativeAge(node.last_heartbeat_at)}</span>
                  </div>
                  <Sparkline
                    values={history}
                    max={100}
                    label={`${node.name} CPU usage sparkline`}
                  />
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
