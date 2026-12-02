import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiClientError, botsApi } from '../../api/client';
import type { BotLogResponse, WsEventPayload } from '../../types/api';
import { parseAnsiLine } from '../../utils/ansi';
import { formatTime } from '../../utils/format';
import { ErrorBanner, type StructuredErrorInfo } from '../ErrorBanner';
import { IconDownload, IconSearch } from '../Icons';
import { TelemetryFreshnessPill, type StreamStatus } from '../TelemetryFreshnessPill';

interface BotConsoleTabProps {
  botId: string;
}

export function BotConsoleTab({ botId }: BotConsoleTabProps) {
  const [logs, setLogs] = useState<BotLogResponse[]>([]);
  const [query, setQuery] = useState('');
  const [streamFilter, setStreamFilter] = useState('');
  const [levelFilter, setLevelFilter] = useState('');
  const [autoScroll, setAutoScroll] = useState(true);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<StructuredErrorInfo | null>(null);
  const [streamStatus, setStreamStatus] = useState<StreamStatus>('reconnecting');
  const [lastUpdatedMs, setLastUpdatedMs] = useState(() => Date.now());
  const [latencyMs, setLatencyMs] = useState<number | null>(null);

  const listRef = useRef<HTMLDivElement | null>(null);
  const lastLogIdRef = useRef(0);

  const appendLogLine = useCallback((entry: BotLogResponse) => {
    lastLogIdRef.current = Math.max(lastLogIdRef.current, entry.id);
    setLogs((prev) => {
      if (prev.some((existing) => existing.id === entry.id)) {
        return prev;
      }
      const next = [...prev, entry];
      return next.length > 600 ? next.slice(next.length - 600) : next;
    });
    setLastUpdatedMs(Date.now());
  }, []);

  useEffect(() => {
    let active = true;
    const t0 = performance.now();
    void botsApi
      .getLogs(botId, {
        q: query.trim() || undefined,
        stream: streamFilter || undefined,
        level: levelFilter || undefined,
        limit: 200,
      })
      .then((data) => {
        if (!active) return;
        setLatencyMs(Math.max(1, Math.round(performance.now() - t0)));
        setLogs(data);
        const last = data[data.length - 1];
        if (last) {
          lastLogIdRef.current = Math.max(lastLogIdRef.current, last.id);
        }
        setLastUpdatedMs(Date.now());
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
  }, [botId, query, streamFilter, levelFilter]);

  useEffect(() => {
    let closed = false;
    let ws: WebSocket | null = null;
    let sse: EventSource | null = null;
    let fallbackTimer: number | null = null;

    const connectSseFallback = () => {
      if (closed || typeof EventSource === 'undefined') return;
      setStreamStatus('sse');
      sse = new EventSource(botsApi.logSseUrl(botId, lastLogIdRef.current), {
        withCredentials: true,
      });
      sse.addEventListener('log.line', (evt) => {
        try {
          const parsed = JSON.parse((evt as MessageEvent).data) as BotLogResponse;
          appendLogLine(parsed);
        } catch {
          // Ignore malformed event line.
        }
      });
      sse.onerror = () => {
        setStreamStatus('reconnecting');
      };
    };

    try {
      ws = new WebSocket(botsApi.logWsUrl(botId));
      ws.onopen = () => {
        if (!closed) {
          setStreamStatus('live');
          setLastUpdatedMs(Date.now());
        }
      };
      ws.onmessage = (evt) => {
        try {
          const msg = JSON.parse(String(evt.data)) as WsEventPayload<BotLogResponse>;
          setLastUpdatedMs(Date.now());
          if (msg.event === 'log.line' && msg.data && typeof msg.data.id === 'number') {
            appendLogLine(msg.data);
          }
        } catch {
          // Ignore malformed WebSocket frame.
        }
      };
      ws.onerror = () => {
        if (!closed) {
          setStreamStatus('reconnecting');
        }
      };
      ws.onclose = () => {
        if (!closed) {
          fallbackTimer = window.setTimeout(connectSseFallback, 800);
        }
      };
    } catch {
      connectSseFallback();
    }

    return () => {
      closed = true;
      if (fallbackTimer !== null) window.clearTimeout(fallbackTimer);
      if (ws) ws.close();
      if (sse) sse.close();
    };
  }, [botId, appendLogLine]);

  const visibleLogs = useMemo(() => {
    const q = query.trim().toLowerCase();
    return logs.filter((line) => {
      if (streamFilter && line.stream !== streamFilter) return false;
      if (levelFilter && line.level.toUpperCase() !== levelFilter) return false;
      if (q && !line.message.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [logs, query, streamFilter, levelFilter]);

  useEffect(() => {
    if (autoScroll && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [visibleLogs, autoScroll]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <TelemetryFreshnessPill
          lastUpdatedMs={lastUpdatedMs}
          latencyMs={latencyMs}
          streamStatus={streamStatus}
        />
        <div className="flex items-center gap-2">
          <label className="inline-flex items-center gap-1.5 text-xs text-[var(--text-secondary)] cursor-pointer">
            <input
              type="checkbox"
              checked={autoScroll}
              onChange={(e) => setAutoScroll(e.target.checked)}
              className="w-4 h-4 accent-sky-700"
            />
            <span>Auto-scroll</span>
          </label>
          <a
            href={botsApi.logDownloadUrl(botId)}
            download
            className="touch-target min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] hover:bg-[var(--bg-subtle)] text-xs font-medium inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          >
            <IconDownload className="w-3.5 h-3.5" />
            <span>Download Raw Log</span>
          </a>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
        <div className="relative sm:col-span-1">
          <label htmlFor="console-search" className="sr-only">
            Search log lines
          </label>
          <IconSearch className="w-4 h-4 text-[var(--text-secondary)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
          <input
            id="console-search"
            type="search"
            autoComplete="off"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Keyword search…"
            className="w-full min-h-[38px] pl-9 pr-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          />
        </div>

        <div>
          <label htmlFor="console-stream-filter" className="sr-only">
            Filter by stream
          </label>
          <select
            id="console-stream-filter"
            value={streamFilter}
            onChange={(e) => setStreamFilter(e.target.value)}
            className="w-full min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-xs text-[var(--text-primary)]"
          >
            <option value="">All Streams (stdout + stderr)</option>
            <option value="stdout">stdout only</option>
            <option value="stderr">stderr only</option>
            <option value="system">system only</option>
          </select>
        </div>

        <div>
          <label htmlFor="console-level-filter" className="sr-only">
            Filter by severity
          </label>
          <select
            id="console-level-filter"
            value={levelFilter}
            onChange={(e) => setLevelFilter(e.target.value)}
            className="w-full min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-xs text-[var(--text-primary)]"
          >
            <option value="">All Severities</option>
            <option value="INFO">INFO</option>
            <option value="WARNING">WARNING</option>
            <option value="ERROR">ERROR</option>
          </select>
        </div>
      </div>

      {error ? <ErrorBanner error={error} onDismiss={() => setError(null)} /> : null}

      <div
        ref={listRef}
        role="log"
        aria-label="Live bot console output"
        className="h-[430px] overflow-y-auto rounded-xl border border-[var(--border-hairline)] bg-slate-950 text-slate-100 p-3 font-mono text-xs leading-relaxed drawer-scroll"
      >
        {loading && visibleLogs.length === 0 ? (
          <p className="text-slate-400">Loading console buffer…</p>
        ) : visibleLogs.length === 0 ? (
          <p className="text-slate-400">
            No log lines match the active filter. Start the bot to stream live stdout/stderr.
          </p>
        ) : (
          visibleLogs.map((entry) => {
            const segments = parseAnsiLine(entry.message);
            const streamBadge =
              entry.stream === 'stderr' || entry.level === 'ERROR'
                ? 'text-rose-400'
                : entry.stream === 'system'
                  ? 'text-sky-400'
                  : 'text-emerald-400';

            return (
              <div
                key={entry.id}
                className="flex items-start gap-2 py-0.5 hover:bg-slate-900/70 rounded px-1"
              >
                <span className="text-slate-500 shrink-0 tabular-nums select-none">
                  {formatTime(entry.created_at)}
                </span>
                <span className={`shrink-0 uppercase text-[10px] pt-0.5 ${streamBadge}`}>
                  [{entry.stream}]
                </span>
                <span className="whitespace-pre-wrap break-all min-w-0 flex-1">
                  {segments.map((seg, i) => (
                    <span key={i} className={seg.className}>
                      {seg.text}
                    </span>
                  ))}
                </span>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
