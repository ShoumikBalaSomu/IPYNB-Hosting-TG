import { useEffect, useState } from 'react';
import { formatLatency, formatRelativeAge } from '../utils/format';

export type StreamStatus = 'live' | 'sse' | 'reconnecting';

interface TelemetryFreshnessPillProps {
  lastUpdatedMs: number;
  latencyMs: number | null;
  streamStatus: StreamStatus;
}

export function TelemetryFreshnessPill({
  lastUpdatedMs,
  latencyMs,
  streamStatus,
}: TelemetryFreshnessPillProps) {
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    const id = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
    return () => window.clearInterval(id);
  }, []);

  const badgeStyles =
    streamStatus === 'live'
      ? 'bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-950/60 dark:text-emerald-300 dark:border-emerald-800'
      : streamStatus === 'sse'
        ? 'bg-sky-50 text-sky-800 border-sky-200 dark:bg-sky-950/60 dark:text-sky-300 dark:border-sky-800'
        : 'bg-amber-50 text-amber-900 border-amber-200 dark:bg-amber-950/60 dark:text-amber-300 dark:border-amber-800';

  const statusText =
    streamStatus === 'live'
      ? 'WS Live'
      : streamStatus === 'sse'
        ? 'SSE Stream'
        : 'Reconnecting…';

  return (
    <div
      className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-full border text-xs font-medium tabular-nums ${badgeStyles}`}
      aria-live="polite"
    >
      <span
        aria-hidden="true"
        className={`w-2 h-2 rounded-full shrink-0 ${
          streamStatus === 'live'
            ? 'bg-emerald-600 dark:bg-emerald-400'
            : streamStatus === 'sse'
              ? 'bg-sky-600 dark:bg-sky-400'
              : 'bg-amber-600 dark:bg-amber-400'
        }`}
      />
      <span>{statusText}</span>
      <span aria-hidden="true" className="opacity-45">
        |
      </span>
      <span>Updated {formatRelativeAge(lastUpdatedMs, nowMs)}</span>
      {latencyMs !== null ? (
        <>
          <span aria-hidden="true" className="opacity-45">
            |
          </span>
          <span>{formatLatency(latencyMs)} latency</span>
        </>
      ) : null}
    </div>
  );
}
