import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { ApiClientError, monitoringApi, nodesApi, webhooksApi } from '../api/client';
import type {
  AlertRuleResponse,
  BotResponse,
  MetricSampleResponse,
  NodeResponse,
  WebhookResponse,
} from '../types/api';
import { formatBytes, formatMb, formatPercent, formatRelativeAge } from '../utils/format';
import { ConfirmDangerModal } from './ConfirmDangerModal';
import { ErrorBanner, type StructuredErrorInfo } from './ErrorBanner';
import { IconTrash } from './Icons';
import { SlideDrawer } from './SlideDrawer';
import { Sparkline } from './Sparkline';
import { StatusBadge } from './StatusBadge';

interface ServerFederationDrawerProps {
  open: boolean;
  nodes: NodeResponse[];
  bots: BotResponse[];
  canOperate: boolean;
  isAdmin: boolean;
  onClose: () => void;
  onFleetChanged: () => void;
}

export function ServerFederationDrawer(props: ServerFederationDrawerProps) {
  return (
    <SlideDrawer
      open={props.open}
      title="Servers, Telemetry & Alerting"
      subtitle="Federated worker nodes, threshold alert rules, and SSRF-guarded webhook targets"
      onClose={props.onClose}
      widthClass="max-w-4xl"
    >
      {props.open ? <ServerFederationBody {...props} /> : null}
    </SlideDrawer>
  );
}

function ServerFederationBody({
  nodes,
  bots,
  canOperate,
  isAdmin,
  onFleetChanged,
}: ServerFederationDrawerProps) {
  const [tab, setTab] = useState<'nodes' | 'alerts' | 'webhooks'>('nodes');
  const [selectedScope, setSelectedScope] = useState<'node' | 'bot'>('node');
  const [selectedTargetId, setSelectedTargetId] = useState(() => nodes[0]?.id ?? '');
  const [metrics, setMetrics] = useState<MetricSampleResponse[]>([]);
  const [rules, setRules] = useState<AlertRuleResponse[]>([]);
  const [webhooks, setWebhooks] = useState<WebhookResponse[]>([]);
  const [error, setError] = useState<StructuredErrorInfo | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [ruleName, setRuleName] = useState('');
  const [ruleTargetType, setRuleTargetType] = useState<'node' | 'bot' | 'all'>('node');
  const [ruleMetric, setRuleMetric] = useState<'cpu_percent' | 'ram_percent' | 'ram_mb' | 'disk_percent'>('cpu_percent');
  const [ruleThreshold, setRuleThreshold] = useState('85');
  const [ruleDuration, setRuleDuration] = useState('10');

  const [whName, setWhName] = useState('');
  const [whProvider, setWhProvider] = useState<'discord' | 'telegram' | 'slack' | 'http'>('discord');
  const [whUrl, setWhUrl] = useState('');
  const [whSecret, setWhSecret] = useState('');

  const [nodeToDelete, setNodeToDelete] = useState<NodeResponse | null>(null);
  const [deletingNode, setDeletingNode] = useState(false);

  const loadRulesAndWebhooks = useCallback(async () => {
    try {
      const [rulesList, whList] = await Promise.all([
        monitoringApi.listAlertRules(),
        webhooksApi.list(),
      ]);
      setRules(rulesList);
      setWebhooks(whList);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    }
  }, []);

  useEffect(() => {
    let active = true;
    void Promise.all([monitoringApi.listAlertRules(), webhooksApi.list()])
      .then(([rulesList, whList]) => {
        if (!active) return;
        setRules(rulesList);
        setWebhooks(whList);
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
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    const target =
      selectedTargetId || (selectedScope === 'node' ? nodes[0]?.id : bots[0]?.id);
    if (!target) {
      return;
    }
    void monitoringApi
      .metrics({
        scope: selectedScope,
        target_id: target,
        minutes: 60,
        limit: 120,
      })
      .then((samples) => {
        if (active) setMetrics(samples);
      })
      .catch(() => {
        // Ignore transient chart loading errors.
      });
    return () => {
      active = false;
    };
  }, [selectedScope, selectedTargetId, nodes, bots]);

  const handleDrainNode = async (nodeId: string, nodeName: string) => {
    setError(null);
    setNotice(null);
    try {
      const res = await nodesApi.drain(nodeId);
      setNotice(`Drained ${nodeName}; reassigned ${res.reassigned.length} bot(s).`);
      onFleetChanged();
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

  const handleConfirmDeleteNode = async () => {
    if (!nodeToDelete) return;
    setDeletingNode(true);
    setError(null);
    try {
      await nodesApi.delete(nodeToDelete.id);
      setNotice(`Removed standby node ${nodeToDelete.name}.`);
      setNodeToDelete(null);
      onFleetChanged();
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
      setNodeToDelete(null);
    } finally {
      setDeletingNode(false);
    }
  };

  const handleCreateRule = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const created = await monitoringApi.createAlertRule({
        name: ruleName.trim(),
        target_type: ruleTargetType,
        metric: ruleMetric,
        threshold: Math.max(1, Number.parseFloat(ruleThreshold) || 85),
        duration_seconds: Math.max(0, Number.parseInt(ruleDuration, 10) || 0),
        enabled: true,
      });
      setRules((prev) => [created, ...prev]);
      setRuleName('');
      setNotice(`Alert rule '${created.name}' activated.`);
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

  const handleDeleteRule = async (ruleId: string) => {
    setError(null);
    try {
      await monitoringApi.deleteAlertRule(ruleId);
      setRules((prev) => prev.filter((r) => r.id !== ruleId));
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

  const handleCreateWebhook = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const created = await webhooksApi.create({
        name: whName.trim(),
        provider: whProvider,
        url: whUrl.trim(),
        secret: whSecret.trim() || undefined,
      });
      setWebhooks((prev) => [created, ...prev]);
      setWhName('');
      setWhUrl('');
      setWhSecret('');
      setNotice(`Webhook '${created.name}' encrypted and saved.`);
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

  const handleTestWebhook = async (id: string) => {
    setError(null);
    setNotice(null);
    try {
      const res = await webhooksApi.test(id);
      if (res.ok) {
        setNotice(`Test delivery succeeded (HTTP ${res.status_code ?? 200}).`);
      } else {
        setError({
          message: `Test delivery returned an error (${res.status_code ?? 'no response'})`,
          explanation: res.error || 'Verify the target URL and network reachability.',
        });
      }
      await loadRulesAndWebhooks();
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

  const handleDeleteWebhook = async (id: string) => {
    setError(null);
    try {
      await webhooksApi.delete(id);
      setWebhooks((prev) => prev.filter((w) => w.id !== id));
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

  const cpuSeries = metrics.map((m) => m.cpu_percent);
  const ramSeries = metrics.map((m) => m.ram_percent);

  return (
    <div className="space-y-5">
      <div
        role="tablist"
        aria-label="Server and alert sections"
        className="flex flex-wrap gap-1.5 p-1 rounded-xl bg-[var(--bg-subtle)] border border-[var(--border-hairline)]"
      >
        {(
          [
            ['nodes', 'Worker Nodes & Charts'],
            ['alerts', 'Threshold Alert Rules'],
            ['webhooks', 'Webhook Targets'],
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

      {tab === 'nodes' ? (
        <div className="space-y-5">
          {/* Time-series metric chart explorer */}
          <section className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">Time-Series Resource Telemetry (Last 60m)</h3>
              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label="Metric scope"
                  value={selectedScope}
                  onChange={(e) => {
                    const nextScope = e.target.value as 'node' | 'bot';
                    setSelectedScope(nextScope);
                    setSelectedTargetId(
                      nextScope === 'node' ? (nodes[0]?.id ?? '') : (bots[0]?.id ?? ''),
                    );
                  }}
                  className="min-h-[36px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs"
                >
                  <option value="node">Worker Node</option>
                  <option value="bot">Bot Process</option>
                </select>
                <select
                  aria-label="Metric target"
                  value={selectedTargetId}
                  onChange={(e) => setSelectedTargetId(e.target.value)}
                  className="min-h-[36px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs"
                >
                  {(selectedScope === 'node' ? nodes : bots).map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3">
                <div className="flex justify-between text-xs mb-1.5 tabular-nums">
                  <span className="font-medium">CPU Usage (%)</span>
                  <span className="font-mono text-[var(--text-secondary)]">
                    Latest {formatPercent(cpuSeries[cpuSeries.length - 1] ?? 0)}
                  </span>
                </div>
                <Sparkline values={cpuSeries} max={100} label="Selected CPU time-series" />
              </div>
              <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3">
                <div className="flex justify-between text-xs mb-1.5 tabular-nums">
                  <span className="font-medium">RAM Usage (%)</span>
                  <span className="font-mono text-[var(--text-secondary)]">
                    Latest {formatPercent(ramSeries[ramSeries.length - 1] ?? 0)}
                  </span>
                </div>
                <Sparkline
                  values={ramSeries}
                  max={100}
                  label="Selected RAM time-series"
                  strokeClass="stroke-emerald-600 dark:stroke-emerald-400"
                  fillClass="fill-emerald-500/15 dark:fill-emerald-400/15"
                />
              </div>
            </div>
          </section>

          {/* Nodes roster */}
          <section className="space-y-3">
            <h3 className="text-sm font-semibold">Registered Control &amp; Federated Nodes ({nodes.length})</h3>
            {nodes.map((node) => (
              <div
                key={node.id}
                className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold" translate="no">
                      {node.name}
                    </span>
                    <StatusBadge status={node.status} />
                    <span className="text-[11px] font-mono text-[var(--text-secondary)]">
                      {node.provider} · {node.region}
                    </span>
                  </div>
                  <p className="text-xs text-[var(--text-secondary)] tabular-nums">
                    CPU {formatPercent(node.cpu_percent)} · RAM {formatMb(node.ram_used_mb)} /{' '}
                    {formatMb(node.ram_total_mb)} · Disk {formatPercent(node.disk_percent)} · Net RX{' '}
                    {formatBytes(node.net_recv_bytes)} · Heartbeat{' '}
                    {formatRelativeAge(node.last_heartbeat_at)}
                  </p>
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  {canOperate ? (
                    <button
                      type="button"
                      onClick={() => void handleDrainNode(node.id, node.name)}
                      className="touch-target min-h-[36px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium"
                    >
                      Drain Bots
                    </button>
                  ) : null}
                  {isAdmin && node.node_type !== 'local' ? (
                    <button
                      type="button"
                      onClick={() => setNodeToDelete(node)}
                      className="touch-target min-h-[36px] px-3 rounded-lg border border-rose-300 dark:border-rose-800 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950/60 text-xs font-medium"
                    >
                      Delete
                    </button>
                  ) : null}
                </div>
              </div>
            ))}
          </section>
        </div>
      ) : tab === 'alerts' ? (
        <div className="space-y-4">
          {canOperate ? (
            <form
              onSubmit={handleCreateRule}
              className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3"
            >
              <h3 className="text-sm font-semibold">Create Threshold Alert Rule</h3>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                <div>
                  <label htmlFor="rule-name" className="block text-xs font-medium mb-1">
                    Rule Name
                  </label>
                  <input
                    id="rule-name"
                    type="text"
                    required
                    value={ruleName}
                    onChange={(e) => setRuleName(e.target.value)}
                    placeholder="High Host CPU…"
                    className="w-full min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs"
                  />
                </div>
                <div>
                  <label htmlFor="rule-target" className="block text-xs font-medium mb-1">
                    Target Scope
                  </label>
                  <select
                    id="rule-target"
                    value={ruleTargetType}
                    onChange={(e) => setRuleTargetType(e.target.value as 'node' | 'bot' | 'all')}
                    className="w-full min-h-[38px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs"
                  >
                    <option value="node">Worker Nodes</option>
                    <option value="bot">Running Bots</option>
                    <option value="all">All Targets</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="rule-metric" className="block text-xs font-medium mb-1">
                    Metric
                  </label>
                  <select
                    id="rule-metric"
                    value={ruleMetric}
                    onChange={(e) =>
                      setRuleMetric(
                        e.target.value as 'cpu_percent' | 'ram_percent' | 'ram_mb' | 'disk_percent',
                      )
                    }
                    className="w-full min-h-[38px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs"
                  >
                    <option value="cpu_percent">CPU %</option>
                    <option value="ram_percent">RAM %</option>
                    <option value="ram_mb">RAM MB</option>
                    <option value="disk_percent">Disk %</option>
                  </select>
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label htmlFor="rule-threshold" className="block text-xs font-medium mb-1">
                      Threshold
                    </label>
                    <input
                      id="rule-threshold"
                      type="number"
                      min={1}
                      step="0.5"
                      value={ruleThreshold}
                      onChange={(e) => setRuleThreshold(e.target.value)}
                      className="w-full min-h-[38px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-xs tabular-nums"
                    />
                  </div>
                  <div>
                    <label htmlFor="rule-dur" className="block text-xs font-medium mb-1">
                      Hold (s)
                    </label>
                    <input
                      id="rule-dur"
                      type="number"
                      min={0}
                      value={ruleDuration}
                      onChange={(e) => setRuleDuration(e.target.value)}
                      className="w-full min-h-[38px] px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-xs tabular-nums"
                    />
                  </div>
                </div>
              </div>
              <button
                type="submit"
                className="touch-target min-h-[38px] px-4 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold"
              >
                Add Alert Rule
              </button>
            </form>
          ) : null}

          <div className="space-y-2">
            {rules.length === 0 ? (
              <p className="text-xs text-[var(--text-secondary)]">No alert rules configured.</p>
            ) : (
              rules.map((r) => (
                <div
                  key={r.id}
                  className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-4 py-3 flex items-center justify-between gap-3"
                >
                  <div>
                    <p className="text-xs font-semibold">{r.name}</p>
                    <p className="text-[11px] text-[var(--text-secondary)] tabular-nums">
                      {r.target_type} · {r.metric} &ge; {r.threshold} for {r.duration_seconds}s
                    </p>
                  </div>
                  {canOperate ? (
                    <button
                      type="button"
                      aria-label={`Delete alert rule ${r.name}`}
                      onClick={() => void handleDeleteRule(r.id)}
                      className="touch-target min-w-[36px] min-h-[36px] inline-flex items-center justify-center rounded-lg border border-rose-200 dark:border-rose-800 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950/60"
                    >
                      <IconTrash className="w-3.5 h-3.5" />
                    </button>
                  ) : null}
                </div>
              ))
            )}
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          {canOperate ? (
            <form
              onSubmit={handleCreateWebhook}
              className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3"
            >
              <h3 className="text-sm font-semibold">Add Webhook Alert Target</h3>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="wh-name" className="block text-xs font-medium mb-1">
                    Target Name
                  </label>
                  <input
                    id="wh-name"
                    type="text"
                    required
                    value={whName}
                    onChange={(e) => setWhName(e.target.value)}
                    placeholder="Ops Discord Channel…"
                    className="w-full min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs"
                  />
                </div>
                <div>
                  <label htmlFor="wh-provider" className="block text-xs font-medium mb-1">
                    Provider
                  </label>
                  <select
                    id="wh-provider"
                    value={whProvider}
                    onChange={(e) =>
                      setWhProvider(e.target.value as 'discord' | 'telegram' | 'slack' | 'http')
                    }
                    className="w-full min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs"
                  >
                    <option value="discord">Discord</option>
                    <option value="telegram">Telegram</option>
                    <option value="slack">Slack</option>
                    <option value="http">Generic HTTP POST</option>
                  </select>
                </div>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="wh-url" className="block text-xs font-medium mb-1">
                    HTTPS Webhook URL (SSRF-guarded)
                  </label>
                  <input
                    id="wh-url"
                    type="url"
                    required
                    autoComplete="off"
                    spellCheck={false}
                    value={whUrl}
                    onChange={(e) => setWhUrl(e.target.value)}
                    placeholder="https://discord.com/api/webhooks/…"
                    className="w-full min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-xs"
                  />
                </div>
                <div>
                  <label htmlFor="wh-secret" className="block text-xs font-medium mb-1">
                    Optional HMAC Signing Secret
                  </label>
                  <input
                    id="wh-secret"
                    type="password"
                    autoComplete="new-password"
                    value={whSecret}
                    onChange={(e) => setWhSecret(e.target.value)}
                    placeholder="Optional…"
                    className="w-full min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-xs"
                  />
                </div>
              </div>
              <button
                type="submit"
                className="touch-target min-h-[38px] px-4 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold"
              >
                Encrypt &amp; Save Webhook
              </button>
            </form>
          ) : null}

          <div className="space-y-2">
            {webhooks.length === 0 ? (
              <p className="text-xs text-[var(--text-secondary)]">No webhook targets configured.</p>
            ) : (
              webhooks.map((wh) => (
                <div
                  key={wh.id}
                  className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-semibold">{wh.name}</span>
                      <span className="px-2 py-0.5 rounded bg-[var(--bg-subtle)] text-[10px] font-mono uppercase">
                        {wh.provider}
                      </span>
                    </div>
                    <p className="text-[11px] font-mono text-[var(--text-secondary)] truncate" translate="no">
                      {wh.url_masked}
                    </p>
                    {wh.last_error ? (
                      <p className="text-[11px] text-rose-700 dark:text-rose-300 mt-0.5">
                        Last error: {wh.last_error}
                      </p>
                    ) : null}
                  </div>
                  {canOperate ? (
                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => void handleTestWebhook(wh.id)}
                        className="touch-target min-h-[36px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium"
                      >
                        Send Test
                      </button>
                      <button
                        type="button"
                        aria-label={`Delete webhook ${wh.name}`}
                        onClick={() => void handleDeleteWebhook(wh.id)}
                        className="touch-target min-w-[36px] min-h-[36px] inline-flex items-center justify-center rounded-lg border border-rose-200 dark:border-rose-800 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950/60"
                      >
                        <IconTrash className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  ) : null}
                </div>
              ))
            )}
          </div>
        </div>
      )}

      <ConfirmDangerModal
        open={nodeToDelete !== null}
        title="Remove Federated Standby Node"
        description={`Removing node '${nodeToDelete?.name ?? ''}' unregisters it from the cluster.`}
        expectedPhrase={nodeToDelete?.name ?? 'CONFIRM'}
        confirmLabel="Remove Node"
        isSubmitting={deletingNode}
        onCancel={() => setNodeToDelete(null)}
        onConfirm={handleConfirmDeleteNode}
      />
    </div>
  );
}
