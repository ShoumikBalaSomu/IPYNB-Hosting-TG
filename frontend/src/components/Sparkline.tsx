import { memo, useId } from 'react';

interface SparklineProps {
  values: number[];
  max?: number;
  label: string;
  strokeClass?: string;
  fillClass?: string;
  height?: number;
  width?: number;
}

export const Sparkline = memo(function Sparkline({
  values,
  max = 100,
  label,
  strokeClass = 'stroke-sky-600 dark:stroke-sky-400',
  fillClass = 'fill-sky-500/15 dark:fill-sky-400/15',
  height = 36,
  width = 160,
}: SparklineProps) {
  const gradId = useId();
  const safeValues = values.length > 1 ? values : [values[0] ?? 0, values[0] ?? 0];
  const stepX = width / Math.max(1, safeValues.length - 1);
  const clampedMax = Math.max(1, max);

  const coords = safeValues.map((val, idx) => {
    const x = Number((idx * stepX).toFixed(1));
    const norm = Math.min(1, Math.max(0, val / clampedMax));
    const y = Number((height - 2 - norm * (height - 4)).toFixed(1));
    return { x, y };
  });

  const linePath = coords
    .map((pt, i) => `${i === 0 ? 'M' : 'L'} ${pt.x} ${pt.y}`)
    .join(' ');
  const areaPath = `${linePath} L ${width} ${height} L 0 ${height} Z`;

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="w-full h-9 overflow-visible"
      role="img"
      aria-label={label}
      preserveAspectRatio="none"
    >
      <defs>
        <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopOpacity="0.35" />
          <stop offset="100%" stopOpacity="0.02" />
        </linearGradient>
      </defs>
      <path d={areaPath} className={fillClass} />
      <path
        d={linePath}
        fill="none"
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeLinejoin="round"
        className={strokeClass}
      />
    </svg>
  );
});
