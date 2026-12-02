import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiClientError,
  authApi,
  botsApi,
  monitoringApi,
  setLatencyObserver,
  setUnauthorizedObserver,
} from './api/client';
import { AttentionPanel } from './components/AttentionPanel';
import { AuthView } from './components/AuthView';
import { BotDetailDrawer } from './components/BotDetailDrawer';
import { BotsOverviewSection, type PendingAction } from './components/BotsOverviewSection';
import { ErrorBanner, type StructuredErrorInfo } from './components/ErrorBanner';
import { IconServer, IconShield } from './components/Icons';
import { ImportBotModal } from './components/ImportBotModal';
import { OverviewKpis } from './components/OverviewKpis';
import { SecurityAuditDrawer } from './components/SecurityAuditDrawer';
import { ServerFederationDrawer } from './components/ServerFederationDrawer';
import { ServersOverviewSection } from './components/ServersOverviewSection';
import type { StreamStatus } from './components/TelemetryFreshnessPill';
import { TelemetryFreshnessPill } from './components/TelemetryFreshnessPill';
import { ThemeToggle } from './components/ThemeToggle';
import type {
  AuthSessionResponse,
  BotResponse,
  IncidentResponse,
  NodeResponse,
  UserSummary,
  WsEventPayload,
} from './types/api';
import { formatUptime } from './utils/format';
import { applyTheme, resolveInitialTheme, type ThemeMode } from './utils/theme';
import {
  readUrlState,
  writeUrlState,
  type BotDrawerTab,
  type GlobalDrawer,
} from './utils/urlState';

export function App() {
  const [theme, setTheme] = useState<ThemeMode>(() => resolveInitialTheme());
  const [bootLoading, setBootLoading] = useState(true);
  const [hasUsers, setHasUsers] = useState(true);
  const [user, setUser] = useState<UserSummary | null>(null);

  const [bots, setBots] = useState<BotResponse[]>([]);
  const [nodes, setNodes] = useState<NodeResponse[]>([]);
  const [incidents, setIncidents] = useState<IncidentResponse[]>([]);
  const [nodeHistory, setNodeHistory] = useState<Record<string, number[]>>({});

  const [pendingActions, setPendingActions] = useState<Record<string, PendingAction | undefined>>({});
  const [globalError, setGlobalError] = useState<StructuredErrorInfo | null>(null);

  const [streamStatus, setStreamStatus] = useState<StreamStatus>('reconnecting');
  const [lastUpdatedMs, setLastUpdatedMs] = useState(() => Date.now());
  const [latencyMs, setLatencyMs] = useState<number | null>(null);

  const initialUrl = useMemo(() => readUrlState(), []);
  const [selectedBotId, setSelectedBotId] = useState<string | null>(initialUrl.botId);
  const [botDrawerTab, setBotDrawerTab] = useState<BotDrawerTab>(initialUrl.tab);
  const [globalDrawer, setGlobalDrawer] = useState<GlobalDrawer>(initialUrl.drawer);
  const [searchQuery, setSearchQuery] = useState<string>(initialUrl.q);

  const seededNodesRef = useRef<Set<string>>(new Set());

  const handleToggleTheme = useCallback(() => {
    setTheme((curr) => {
      const next: ThemeMode = curr === 'dark' ? 'light' : 'dark';
      applyTheme(next, true);
      return next;
    });
  }, []);

  useEffect(() => {
    setLatencyObserver((ms) => setLatencyMs(ms));
    setUnauthorizedObserver(() => {
      setUser(null);
    });
    return () => {
      setLatencyObserver(null);
      setUnauthorizedObserver(null);
    };
  }, []);

  useEffect(() => {
    writeUrlState({
      botId: selectedBotId,
      tab: botDrawerTab,
      drawer: globalDrawer,
      q: searchQuery,
    });
  }, [selectedBotId, botDrawerTab, globalDrawer, searchQuery]);

  // Non-failing initial auth + bootstrap probe (0 console 401 errors when unauthenticated)
  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const status = await authApi.session();
        if (!active) return;
        setHasUsers(status.has_users);
        setUser(status.authenticated && status.session ? status.session.user : null);
      } catch {
        if (!active) return;
        setUser(null);
      } finally {
        if (active) {
          setBootLoading(false);
        }
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  const refreshOverview = useCallback(async () => {
    if (!user) return;
    try {
      const ov = await monitoringApi.overview();
      setBots(ov.bots);
      setNodes(ov.nodes);
      setIncidents(ov.recent_incidents);
      setLastUpdatedMs(Date.now());

      setNodeHistory((prev) => {
        const next = { ...prev };
        for (const n of ov.nodes) {
          const curr = next[n.id] ?? [];
          const updated = [...curr, n.cpu_percent];
          next[n.id] = updated.length > 30 ? updated.slice(updated.length - 30) : updated;
        }
        return next;
      });

      // Seed historical sparklines once per node
      for (const node of ov.nodes) {
        if (!seededNodesRef.current.has(node.id)) {
          seededNodesRef.current.add(node.id);
          void monitoringApi
            .metrics({ scope: 'node', target_id: node.id, minutes: 30, limit: 30 })
            .then((samples) => {
              if (samples.length > 0) {
                setNodeHistory((prev) => ({
                  ...prev,
                  [node.id]: samples.map((s) => s.cpu_percent),
                }));
              }
            })
            .catch(() => {
              // Non-fatal if history fetch skips.
            });
        }
      }
    } catch (err) {
      if (err instanceof ApiClientError && err.status !== 401) {
        setGlobalError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    }
  }, [user]);

  useEffect(() => {
    if (!user) return;
    let active = true;
    const syncOnce = async () => {
      if (!active) return;
      await refreshOverview();
    };
    void Promise.resolve().then(syncOnce);
    const pollId = window.setInterval(() => {
      void syncOnce();
    }, 15000);
    return () => {
      active = false;
      window.clearInterval(pollId);
    };
  }, [user, refreshOverview]);

  // Global real-time WebSocket stream with SSE fallback
  useEffect(() => {
    if (!user) return;
    let closed = false;
    let ws: WebSocket | null = null;
    let sse: EventSource | null = null;
    let reconnectTimer: number | null = null;

    const handleRealtimeEvent = (msg: WsEventPayload) => {
      setLastUpdatedMs(Date.now());
      if (msg.event === 'ping') return;

      if (msg.event === 'metrics.sample') {
        const data = msg.data as {
          node_id?: string;
          active_bots?: number;
          host?: {
            cpu_percent?: number;
            ram_percent?: number;
            ram_used_mb?: number;
            ram_total_mb?: number;
            disk_percent?: number;
            disk_read_bytes?: number;
            disk_write_bytes?: number;
            net_sent_bytes?: number;
            net_recv_bytes?: number;
          };
        };
        if (data.node_id && data.host) {
          const nodeId = data.node_id;
          const host = data.host;
          setNodes((prev) =>
            prev.map((n) =>
              n.id === nodeId
                ? {
                    ...n,
                    status: 'Online',
                    cpu_percent: host.cpu_percent ?? n.cpu_percent,
                    ram_percent: host.ram_percent ?? n.ram_percent,
                    ram_used_mb: host.ram_used_mb ?? n.ram_used_mb,
                    ram_total_mb: host.ram_total_mb ?? n.ram_total_mb,
                    disk_percent: host.disk_percent ?? n.disk_percent,
                    disk_read_bytes: host.disk_read_bytes ?? n.disk_read_bytes,
                    disk_write_bytes: host.disk_write_bytes ?? n.disk_write_bytes,
                    net_sent_bytes: host.net_sent_bytes ?? n.net_sent_bytes,
                    net_recv_bytes: host.net_recv_bytes ?? n.net_recv_bytes,
                    active_bots: data.active_bots ?? n.active_bots,
                    last_heartbeat_at: new Date().toISOString(),
                  }
                : n,
            ),
          );
          if (typeof host.cpu_percent === 'number') {
            const cpu = host.cpu_percent;
            setNodeHistory((prev) => {
              const curr = prev[nodeId] ?? [];
              const next = [...curr, cpu];
              return {
                ...prev,
                [nodeId]: next.length > 30 ? next.slice(next.length - 30) : next,
              };
            });
          }
        }
        return;
      }

      if (msg.event === 'bot.status') {
        const d = msg.data as {
          bot_id?: string;
          status?: string;
          desired_state?: string;
          pid?: number | null;
          restart_count?: number;
          last_exit_code?: number | null;
          assigned_node_id?: string | null;
        };
        if (d.bot_id) {
          setBots((prev) =>
            prev.map((b) =>
              b.id === d.bot_id
                ? {
                    ...b,
                    status: d.status ?? b.status,
                    desired_state: d.desired_state ?? b.desired_state,
                    pid: d.pid !== undefined ? d.pid : b.pid,
                    restart_count: d.restart_count ?? b.restart_count,
                    last_exit_code:
                      d.last_exit_code !== undefined ? d.last_exit_code : b.last_exit_code,
                    assigned_node_id:
                      d.assigned_node_id !== undefined ? d.assigned_node_id : b.assigned_node_id,
                    last_heartbeat_at: new Date().toISOString(),
                  }
                : b,
            ),
          );
          if (d.status === 'Crashed' || d.status === 'Degraded/Restarting') {
            void refreshOverview();
          }
        }
        return;
      }

      if (
        msg.event === 'node.heartbeat' ||
        msg.event === 'node.registered' ||
        msg.event === 'node.offline' ||
        msg.event === 'failover.triggered' ||
        msg.event === 'threshold.exceeded'
      ) {
        void refreshOverview();
      }
    };

    const connectSse = () => {
      if (closed || typeof EventSource === 'undefined') return;
      setStreamStatus('sse');
      sse = new EventSource(monitoringApi.eventsSseUrl(), { withCredentials: true });
      const eventTypes = [
        'bot.status',
        'metrics.sample',
        'node.heartbeat',
        'node.registered',
        'node.offline',
        'failover.triggered',
        'threshold.exceeded',
      ];
      for (const evtName of eventTypes) {
        sse.addEventListener(evtName, (evt) => {
          try {
            const parsed = JSON.parse((evt as MessageEvent).data) as WsEventPayload;
            handleRealtimeEvent(parsed);
          } catch {
            // Ignore malformed SSE event.
          }
        });
      }
      sse.onerror = () => {
        setStreamStatus('reconnecting');
      };
    };

    const connectWs = () => {
      if (closed) return;
      try {
        ws = new WebSocket(monitoringApi.eventsWsUrl());
        ws.onopen = () => {
          if (!closed) {
            setStreamStatus('live');
            setLastUpdatedMs(Date.now());
          }
        };
        ws.onmessage = (evt) => {
          try {
            const parsed = JSON.parse(String(evt.data)) as WsEventPayload;
            handleRealtimeEvent(parsed);
          } catch {
            // Ignore malformed WS message.
          }
        };
        ws.onerror = () => {
          if (!closed) setStreamStatus('reconnecting');
        };
        ws.onclose = () => {
          if (!closed) {
            reconnectTimer = window.setTimeout(connectSse, 1000);
          }
        };
      } catch {
        connectSse();
      }
    };

    connectWs();

    return () => {
      closed = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (ws) ws.close();
      if (sse) sse.close();
    };
  }, [user, refreshOverview]);

  const handleAuthenticated = (session: AuthSessionResponse) => {
    setHasUsers(true);
    setUser(session.user);
    setGlobalError(null);
  };

  const handleLogout = async () => {
    await authApi.logout();
    setUser(null);
    setSelectedBotId(null);
    setGlobalDrawer(null);
  };

  const handleLifecycleAction = useCallback(
    async (bot: BotResponse, action: 'start' | 'stop' | 'restart') => {
      const pendingState: PendingAction =
        action === 'start' ? 'starting' : action === 'stop' ? 'stopping' : 'restarting';

      setGlobalError(null);
      setPendingActions((prev) => ({ ...prev, [bot.id]: pendingState }));

      try {
        const updated =
          action === 'start'
            ? await botsApi.start(bot.id)
            : action === 'stop'
              ? await botsApi.stop(bot.id)
              : await botsApi.restart(bot.id);

        setBots((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
        setLastUpdatedMs(Date.now());
      } catch (err) {
        if (err instanceof ApiClientError) {
          setGlobalError({
            message: `${bot.name}: ${err.message}`,
            explanation: err.explanation,
            traceback: err.traceback ?? undefined,
          });
        } else {
          setGlobalError({
            message: `Failed to ${action} ${bot.name}.`,
            explanation: 'Reverted optimistic state. Check backend status and retry.',
          });
        }
      } finally {
        setPendingActions((prev) => {
          const next = { ...prev };
          delete next[bot.id];
          return next;
        });
      }
    },
    [],
  );

  const handleResolveIncident = useCallback(
    async (incidentId: string) => {
      setGlobalError(null);
      try {
        const updated = await monitoringApi.resolveIncident(incidentId);
        setIncidents((prev) => prev.map((i) => (i.id === updated.id ? updated : i)));
      } catch (err) {
        if (err instanceof ApiClientError) {
          setGlobalError({
            message: err.message,
            explanation: err.explanation,
            traceback: err.traceback ?? undefined,
          });
        }
      }
    },
    [],
  );

  const selectedBot = useMemo(
    () => bots.find((b) => b.id === selectedBotId) ?? null,
    [bots, selectedBotId],
  );

  if (bootLoading) {
    return (
      <div className="min-h-screen bg-[var(--bg-canvas)] text-[var(--text-primary)] flex items-center justify-center">
        <p className="text-sm font-medium text-[var(--text-secondary)]">
          Connecting to IPYNB Host control plane…
        </p>
      </div>
    );
  }

  if (!user) {
    return (
      <AuthView
        hasUsers={hasUsers}
        theme={theme}
        onToggleTheme={handleToggleTheme}
        onAuthenticated={handleAuthenticated}
      />
    );
  }

  const canOperate = user.role === 'admin' || user.role === 'operator';
  const isAdmin = user.role === 'admin';

  const onlineBots = bots.filter(
    (b) => b.status === 'Online' || b.status === 'Starting',
  ).length;
  const healthyNodes = nodes.filter((n) => n.status === 'Online').length;
  const avgUptime24h =
    bots.length > 0
      ? bots.reduce((sum, b) => sum + (b.uptime?.uptime_24h ?? 100), 0) / bots.length
      : null;
  const openIncidentCount = incidents.filter((i) => i.status === 'open').length;
  const astWarningBots = bots.filter(
    (b) =>
      b.ast_warning_count > 0 &&
      (b.ast_risk_level === 'high' || b.ast_risk_level === 'critical'),
  ).length;
  const attentionCount = openIncidentCount + astWarningBots + (nodes.length - healthyNodes);

  return (
    <div className="min-h-screen bg-[var(--bg-canvas)] text-[var(--text-primary)] flex flex-col">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:px-4 focus:py-2 focus:rounded-lg focus:bg-sky-700 focus:text-white focus:text-xs focus:font-semibold"
      >
        Skip to main content
      </a>

      <header className="sticky top-0 z-30 border-b border-[var(--border-hairline)] bg-[var(--bg-surface)]/95 backdrop-blur-sm">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-lg bg-sky-700 text-white flex items-center justify-center shrink-0">
              <IconShield className="w-5 h-5" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h1 className="text-sm sm:text-base font-semibold tracking-tight truncate" translate="no">
                  IPYNB Host
                </h1>
                <span className="hidden md:inline-block px-2 py-0.5 rounded bg-[var(--bg-subtle)] text-[11px] font-mono text-[var(--text-secondary)] tabular-nums">
                  {avgUptime24h !== null ? `${formatUptime(avgUptime24h)} 24h` : 'Ready'}
                </span>
              </div>
              <p className="text-[11px] text-[var(--text-secondary)] truncate">
                Federated Notebook Bot Control Plane
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <TelemetryFreshnessPill
              lastUpdatedMs={lastUpdatedMs}
              latencyMs={latencyMs}
              streamStatus={streamStatus}
            />

            <button
              type="button"
              aria-label="Nodes & Alerts"
              onClick={() => setGlobalDrawer('nodes')}
              className="touch-target min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium inline-flex items-center gap-1.5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            >
              <IconServer className="w-4 h-4 text-[var(--accent-primary)]" />
              <span className="hidden sm:inline">Nodes &amp; Alerts</span>
            </button>

            <button
              type="button"
              aria-label="Security & Audit"
              onClick={() => setGlobalDrawer('security')}
              className="touch-target min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium inline-flex items-center gap-1.5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            >
              <IconShield className="w-4 h-4 text-[var(--accent-primary)]" />
              <span className="hidden sm:inline">Security &amp; Audit</span>
            </button>

            <ThemeToggle theme={theme} onToggle={handleToggleTheme} />

            <div className="hidden sm:flex items-center gap-1.5 pl-2 border-l border-[var(--border-hairline)]">
              <span className="text-xs font-medium" translate="no">
                {user.username}
              </span>
              <span className="px-1.5 py-0.5 rounded bg-sky-100 dark:bg-sky-950 text-sky-800 dark:text-sky-300 text-[10px] font-mono uppercase">
                {user.role}
              </span>
            </div>

            <button
              type="button"
              onClick={() => void handleLogout()}
              className="touch-target min-h-[40px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            >
              Sign Out
            </button>
          </div>
        </div>
      </header>

      <main
        id="main-content"
        className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 py-6 space-y-6"
      >
        <OverviewKpis
          onlineBots={onlineBots}
          totalBots={bots.length}
          avgUptime24h={avgUptime24h}
          healthyNodes={healthyNodes}
          totalNodes={nodes.length}
          attentionCount={attentionCount}
        />

        {globalError ? (
          <ErrorBanner error={globalError} onDismiss={() => setGlobalError(null)} />
        ) : null}

        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          <div className="lg:col-span-7 min-w-0">
            <BotsOverviewSection
              bots={bots}
              nodes={nodes}
              searchQuery={searchQuery}
              onSearchChange={setSearchQuery}
              pendingActions={pendingActions}
              canOperate={canOperate}
              onLifecycleAction={(bot, action) => void handleLifecycleAction(bot, action)}
              onOpenBotDrawer={(botId, tab) => {
                setSelectedBotId(botId);
                setBotDrawerTab(tab);
              }}
              onOpenImport={() => setGlobalDrawer('import')}
            />
          </div>

          <div className="lg:col-span-5 min-w-0 space-y-6">
            <AttentionPanel
              incidents={incidents}
              bots={bots}
              nodes={nodes}
              canOperate={canOperate}
              onInspectBot={(botId, tab) => {
                setSelectedBotId(botId);
                setBotDrawerTab(tab);
              }}
              onResolveIncident={(id) => void handleResolveIncident(id)}
              onOpenNodes={() => setGlobalDrawer('nodes')}
            />

            <ServersOverviewSection
              nodes={nodes}
              nodeHistory={nodeHistory}
              onOpenFederation={() => setGlobalDrawer('nodes')}
            />
          </div>
        </div>
      </main>

      <BotDetailDrawer
        bot={selectedBot}
        activeTab={botDrawerTab}
        nodes={nodes}
        canOperate={canOperate}
        pendingAction={selectedBot ? pendingActions[selectedBot.id] : undefined}
        onChangeTab={setBotDrawerTab}
        onClose={() => setSelectedBotId(null)}
        onLifecycleAction={(bot, action) => void handleLifecycleAction(bot, action)}
        onBotUpdated={(updated) => {
          setBots((prev) => prev.map((b) => (b.id === updated.id ? updated : b)));
          setLastUpdatedMs(Date.now());
        }}
        onBotDeleted={(deletedId) => {
          setBots((prev) => prev.filter((b) => b.id !== deletedId));
          setSelectedBotId(null);
          void refreshOverview();
        }}
        onRefreshFleet={() => void refreshOverview()}
      />

      <ImportBotModal
        open={globalDrawer === 'import'}
        nodes={nodes}
        onClose={() => setGlobalDrawer(null)}
        onImported={(created) => {
          setBots((prev) => [created, ...prev]);
          setSelectedBotId(created.id);
          setBotDrawerTab('notebook');
          void refreshOverview();
        }}
      />

      <ServerFederationDrawer
        open={globalDrawer === 'nodes'}
        nodes={nodes}
        bots={bots}
        canOperate={canOperate}
        isAdmin={isAdmin}
        onClose={() => setGlobalDrawer(null)}
        onFleetChanged={() => void refreshOverview()}
      />

      <SecurityAuditDrawer
        open={globalDrawer === 'security'}
        user={user}
        onClose={() => setGlobalDrawer(null)}
        onUserUpdated={(updated) => setUser(updated)}
      />
    </div>
  );
}
export default App;
