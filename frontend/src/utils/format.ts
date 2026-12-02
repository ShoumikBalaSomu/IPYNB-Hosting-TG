const percentFormatter = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

const integerFormatter = new Intl.NumberFormat(undefined, {
  maximumFractionDigits: 0,
});

const decimalFormatter = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 1,
  maximumFractionDigits: 2,
});

const timeFormatter = new Intl.DateTimeFormat(undefined, {
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
});

const dateTimeFormatter = new Intl.DateTimeFormat(undefined, {
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
});

export function formatPercent(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return '—';
  }
  return `${percentFormatter.format(value)}%`;
}

export function formatUptime(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return '—';
  }
  const fixed = new Intl.NumberFormat(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return `${fixed.format(value)}%`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) {
    return '—';
  }
  if (bytes < 1024) {
    return `${integerFormatter.format(bytes)}\u00A0B`;
  }
  const units = ['KB', 'MB', 'GB', 'TB'];
  let val = bytes / 1024;
  let unitIdx = 0;
  while (val >= 1024 && unitIdx < units.length - 1) {
    val /= 1024;
    unitIdx += 1;
  }
  return `${decimalFormatter.format(val)}\u00A0${units[unitIdx]}`;
}

export function formatMb(mb: number | null | undefined): string {
  if (mb === null || mb === undefined || Number.isNaN(mb)) {
    return '—';
  }
  if (mb >= 1024) {
    return `${decimalFormatter.format(mb / 1024)}\u00A0GB`;
  }
  return `${decimalFormatter.format(mb)}\u00A0MB`;
}

export function formatLatency(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) {
    return '—';
  }
  return `${integerFormatter.format(Math.max(0, Math.round(ms)))}\u00A0ms`;
}

const NAIVE_ISO_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?$/;

export function parseUtcTimestamp(
  isoOrEpochMs: string | number | null | undefined,
): number | null {
  if (isoOrEpochMs === null || isoOrEpochMs === undefined || isoOrEpochMs === '') {
    return null;
  }
  if (typeof isoOrEpochMs === 'number') {
    return Number.isFinite(isoOrEpochMs) ? isoOrEpochMs : null;
  }
  const trimmed = isoOrEpochMs.trim();
  if (!trimmed) return null;
  const normalized = NAIVE_ISO_RE.test(trimmed)
    ? `${trimmed.replace(' ', 'T')}Z`
    : trimmed;
  const parsed = Date.parse(normalized);
  return Number.isNaN(parsed) ? null : parsed;
}

export function formatRelativeAge(isoOrEpochMs: string | number | null | undefined, nowMs = Date.now()): string {
  if (!isoOrEpochMs) return 'Never';
  const ts = parseUtcTimestamp(isoOrEpochMs);
  if (ts === null) return 'Unknown';
  const diffSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (diffSec < 2) return 'Just now';
  if (diffSec < 60) return `${integerFormatter.format(diffSec)}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${integerFormatter.format(diffMin)}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${integerFormatter.format(diffHr)}h ago`;
  const diffDays = Math.floor(diffHr / 24);
  return `${integerFormatter.format(diffDays)}d ago`;
}

export function formatTime(isoOrEpochMs: string | number | null | undefined): string {
  const ts = parseUtcTimestamp(isoOrEpochMs);
  if (ts === null) return '—';
  return timeFormatter.format(new Date(ts));
}

export function formatDateTime(isoOrEpochMs: string | number | null | undefined): string {
  const ts = parseUtcTimestamp(isoOrEpochMs);
  if (ts === null) return '—';
  return dateTimeFormatter.format(new Date(ts));
}
