import {
  IconAlertTriangle,
  IconCheckCircle,
  IconLoader,
  IconOctagonX,
  IconStopSquare,
} from './Icons';

export type CanonicalStatus =
  | 'online'
  | 'starting'
  | 'degraded'
  | 'stopped'
  | 'crashed';

interface StatusStyle {
  label: string;
  pillClass: string;
  Icon: typeof IconCheckCircle;
  animateIcon?: boolean;
}

const STATUS_MAP: Record<CanonicalStatus, StatusStyle> = {
  online: {
    label: 'Online',
    pillClass:
      'bg-emerald-50 text-emerald-800 border-emerald-300 dark:bg-emerald-950/70 dark:text-emerald-300 dark:border-emerald-700/80',
    Icon: IconCheckCircle,
  },
  starting: {
    label: 'Starting',
    pillClass:
      'bg-sky-50 text-sky-800 border-sky-300 dark:bg-sky-950/70 dark:text-sky-300 dark:border-sky-700/80',
    Icon: IconLoader,
    animateIcon: true,
  },
  degraded: {
    label: 'Degraded / Restarting',
    pillClass:
      'bg-amber-50 text-amber-900 border-amber-300 dark:bg-amber-950/70 dark:text-amber-300 dark:border-amber-700/80',
    Icon: IconAlertTriangle,
  },
  stopped: {
    label: 'Stopped',
    pillClass:
      'bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-200 dark:border-slate-600',
    Icon: IconStopSquare,
  },
  crashed: {
    label: 'Crashed',
    pillClass:
      'bg-rose-50 text-rose-800 border-rose-300 dark:bg-rose-950/70 dark:text-rose-300 dark:border-rose-700/80',
    Icon: IconOctagonX,
  },
};

export function normalizeBotStatus(rawStatus: string | undefined | null): CanonicalStatus {
  const s = (rawStatus ?? 'stopped').toLowerCase().trim();
  if (s === 'online' || s === 'running' || s === 'healthy') return 'online';
  if (s === 'starting' || s === 'stopping' || s === 'restarting_soon') {
    return s === 'starting' ? 'starting' : 'degraded';
  }
  if (s === 'degraded' || s === 'restarting' || s === 'unhealthy' || s === 'warning') {
    return 'degraded';
  }
  if (s === 'crashed' || s === 'failed' || s === 'error' || s === 'offline') {
    return 'crashed';
  }
  return 'stopped';
}

interface StatusBadgeProps {
  status: string;
  labelOverride?: string;
}

export function StatusBadge({ status, labelOverride }: StatusBadgeProps) {
  const normalized = normalizeBotStatus(status);
  const cfg = STATUS_MAP[normalized];
  const { Icon } = cfg;
  const label = labelOverride ?? cfg.label;

  return (
    <span
      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-xs font-medium leading-none whitespace-nowrap ${cfg.pillClass}`}
      data-status={normalized}
    >
      {cfg.animateIcon ? (
        <span className="inline-flex animate-spin motion-reduce:animate-none">
          <Icon className="w-3.5 h-3.5 shrink-0" />
        </span>
      ) : (
        <Icon className="w-3.5 h-3.5 shrink-0" />
      )}
      <span>{label}</span>
    </span>
  );
}
