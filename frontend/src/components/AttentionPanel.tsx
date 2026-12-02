import type { BotResponse, IncidentResponse, NodeResponse } from '../types/api';
import { formatRelativeAge } from '../utils/format';
import { IconAlertTriangle, IconCheckCircle, IconShield } from './Icons';
import type { BotDrawerTab } from '../utils/urlState';

interface AttentionPanelProps {
  incidents: IncidentResponse[];
  bots: BotResponse[];
  nodes: NodeResponse[];
  canOperate: boolean;
  onInspectBot: (botId: string, tab: BotDrawerTab) => void;
  onResolveIncident: (incidentId: string) => void;
  onOpenNodes: () => void;
}

export function AttentionPanel({
  incidents,
  bots,
  nodes,
  canOperate,
  onInspectBot,
  onResolveIncident,
  onOpenNodes,
}: AttentionPanelProps) {
  const openIncidents = incidents.filter((inc) => inc.status === 'open');
  const astRiskBots = bots.filter(
    (b) =>
      b.ast_warning_count > 0 &&
      (b.ast_risk_level === 'critical' || b.ast_risk_level === 'high'),
  );
  const offlineNodes = nodes.filter((n) => n.status !== 'Online');
  const totalIssues = openIncidents.length + astRiskBots.length + offlineNodes.length;

  return (
    <section
      aria-labelledby="attention-heading"
      className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5"
    >
      <div className="flex items-center justify-between gap-2 mb-4">
        <div>
          <h2 id="attention-heading" className="text-base font-semibold text-balance">
            What Needs Attention Now?
          </h2>
          <p className="text-xs text-[var(--text-secondary)]">
            Active crashes, node outages, threshold alerts, and AST safety risks
          </p>
        </div>
        <span
          className={`px-2.5 py-1 rounded-full text-xs font-semibold tabular-nums ${
            totalIssues > 0
              ? 'bg-rose-50 text-rose-800 border border-rose-200 dark:bg-rose-950/70 dark:text-rose-300 dark:border-rose-800'
              : 'bg-emerald-50 text-emerald-800 border border-emerald-200 dark:bg-emerald-950/70 dark:text-emerald-300 dark:border-emerald-800'
          }`}
        >
          {totalIssues} {totalIssues === 1 ? 'item' : 'items'}
        </span>
      </div>

      {totalIssues === 0 ? (
        <div className="rounded-xl border border-emerald-200 dark:border-emerald-800/70 bg-emerald-50/70 dark:bg-emerald-950/30 p-4 flex items-center gap-3 text-emerald-900 dark:text-emerald-200">
          <IconCheckCircle className="w-5 h-5 text-emerald-700 dark:text-emerald-400 shrink-0" />
          <div className="text-xs leading-relaxed">
            <p className="font-semibold">All systems nominal</p>
            <p className="opacity-85">
              Zero open incidents, all worker nodes reporting, and no high-severity AST alerts.
            </p>
          </div>
        </div>
      ) : (
        <ul className="space-y-3">
          {openIncidents.slice(0, 6).map((inc) => (
            <li
              key={inc.id}
              className="rounded-xl border border-rose-200 dark:border-rose-900/80 bg-rose-50/60 dark:bg-rose-950/30 p-3.5"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-start gap-2 min-w-0">
                  <IconAlertTriangle className="w-4 h-4 text-rose-700 dark:text-rose-400 shrink-0 mt-0.5" />
                  <div className="min-w-0">
                    <p className="text-xs font-semibold text-rose-950 dark:text-rose-100 break-words">
                      {inc.title}
                    </p>
                    <p className="mt-0.5 text-xs text-rose-900/85 dark:text-rose-200/85 leading-relaxed">
                      {inc.explanation || inc.detail}
                    </p>
                    <p className="mt-1 text-[11px] text-rose-800/75 dark:text-rose-300/75 tabular-nums">
                      {inc.target_name} · {formatRelativeAge(inc.started_at)}
                      {inc.exit_code !== null ? ` · exit ${inc.exit_code}` : ''}
                    </p>
                  </div>
                </div>
              </div>
              <div className="mt-2.5 flex flex-wrap items-center gap-2">
                {inc.target_type === 'bot' ? (
                  <button
                    type="button"
                    onClick={() => onInspectBot(inc.target_id, 'console')}
                    className="touch-target min-h-[36px] px-3 rounded-lg border border-rose-300 dark:border-rose-700 bg-[var(--bg-surface)] text-xs font-medium text-rose-900 dark:text-rose-100 hover:bg-rose-100 dark:hover:bg-rose-900/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500"
                  >
                    Open Console
                  </button>
                ) : null}
                {canOperate ? (
                  <button
                    type="button"
                    onClick={() => onResolveIncident(inc.id)}
                    className="touch-target min-h-[36px] px-3 rounded-lg bg-rose-700 hover:bg-rose-800 text-white text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500"
                  >
                    Resolve
                  </button>
                ) : null}
              </div>
            </li>
          ))}

          {astRiskBots.map((bot) => (
            <li
              key={`ast-${bot.id}`}
              className="rounded-xl border border-amber-200 dark:border-amber-800/80 bg-amber-50/70 dark:bg-amber-950/30 p-3.5"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-start gap-2 min-w-0">
                  <IconShield className="w-4 h-4 text-amber-800 dark:text-amber-300 shrink-0 mt-0.5" />
                  <div className="min-w-0">
                    <p className="text-xs font-semibold text-amber-950 dark:text-amber-100 truncate">
                      AST Safety Warning ({bot.ast_risk_level}): {bot.name}
                    </p>
                    <p className="mt-0.5 text-xs text-amber-900/85 dark:text-amber-200/85">
                      {bot.ast_warning_count} static analysis findings detected in notebook cells.
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => onInspectBot(bot.id, 'notebook')}
                  className="touch-target min-h-[36px] px-3 rounded-lg border border-amber-300 dark:border-amber-700 bg-[var(--bg-surface)] text-xs font-medium text-amber-950 dark:text-amber-100 hover:bg-amber-100 dark:hover:bg-amber-900/50 shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-500"
                >
                  Review Cells
                </button>
              </div>
            </li>
          ))}

          {offlineNodes.map((node) => (
            <li
              key={`node-${node.id}`}
              className="rounded-xl border border-amber-200 dark:border-amber-800/80 bg-amber-50/70 dark:bg-amber-950/30 p-3.5 flex items-center justify-between gap-2"
            >
              <div className="min-w-0">
                <p className="text-xs font-semibold text-amber-950 dark:text-amber-100 truncate">
                  Node {node.name} is {node.status}
                </p>
                <p className="mt-0.5 text-xs text-amber-900/85 dark:text-amber-200/85 tabular-nums">
                  Last heartbeat {formatRelativeAge(node.last_heartbeat_at)} · {node.provider}
                </p>
              </div>
              <button
                type="button"
                onClick={onOpenNodes}
                className="touch-target min-h-[36px] px-3 rounded-lg border border-amber-300 dark:border-amber-700 bg-[var(--bg-surface)] text-xs font-medium text-amber-950 dark:text-amber-100 hover:bg-amber-100 dark:hover:bg-amber-900/50 shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-500"
              >
                Inspect Node
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
