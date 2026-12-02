import { useState } from 'react';
import { IconAlertTriangle, IconX } from './Icons';

export interface StructuredErrorInfo {
  message: string;
  explanation?: string;
  traceback?: string;
}

interface ErrorBannerProps {
  error: StructuredErrorInfo | null;
  onDismiss?: () => void;
}

export function ErrorBanner({ error, onDismiss }: ErrorBannerProps) {
  const [showTraceback, setShowTraceback] = useState(false);

  if (!error) return null;

  return (
    <div
      role="alert"
      aria-live="polite"
      className="rounded-xl border border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/60 px-4 py-3 text-rose-900 dark:text-rose-100"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-2.5 min-w-0 flex-1">
          <IconAlertTriangle className="w-5 h-5 text-rose-700 dark:text-rose-300 shrink-0 mt-0.5" />
          <div className="min-w-0 flex-1">
            <p className="text-sm font-semibold break-words">{error.message}</p>
            {error.explanation ? (
              <p className="mt-1 text-xs text-rose-800 dark:text-rose-200 leading-relaxed">
                {error.explanation}
              </p>
            ) : null}
            {error.traceback ? (
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => setShowTraceback((prev) => !prev)}
                  className="text-xs font-medium underline underline-offset-2 text-rose-800 dark:text-rose-200 hover:text-rose-950 dark:hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500 rounded"
                >
                  {showTraceback ? 'Hide raw traceback' : 'Show raw traceback'}
                </button>
                {showTraceback ? (
                  <pre className="mt-2 max-h-48 overflow-auto rounded-lg bg-slate-950 text-slate-100 p-3 text-xs font-mono leading-relaxed whitespace-pre-wrap break-all border border-rose-900/60">
                    {error.traceback}
                  </pre>
                ) : null}
              </div>
            ) : null}
          </div>
        </div>
        {onDismiss ? (
          <button
            type="button"
            onClick={onDismiss}
            aria-label="Dismiss error banner"
            className="touch-target min-w-[36px] min-h-[36px] inline-flex items-center justify-center rounded-lg text-rose-800 dark:text-rose-200 hover:bg-rose-200/50 dark:hover:bg-rose-900/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500"
          >
            <IconX className="w-4 h-4" />
          </button>
        ) : null}
      </div>
    </div>
  );
}
