import { useEffect, useId, type ReactNode } from 'react';
import { IconX } from './Icons';

interface SlideDrawerProps {
  open: boolean;
  title: string;
  subtitle?: string;
  onClose: () => void;
  children: ReactNode;
  widthClass?: string;
  headerActions?: ReactNode;
}

export function SlideDrawer({
  open,
  title,
  subtitle,
  onClose,
  children,
  widthClass = 'max-w-3xl',
  headerActions,
}: SlideDrawerProps) {
  const titleId = useId();

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-slate-950/50 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
    >
      <div
        className="flex-1"
        onClick={onClose}
        aria-hidden="true"
      />
      <aside
        className={`w-full ${widthClass} h-full bg-[var(--bg-surface)] border-l border-[var(--border-hairline)] shadow-2xl flex flex-col drawer-scroll`}
      >
        <header className="px-5 py-4 border-b border-[var(--border-hairline)] flex items-start justify-between gap-4 shrink-0">
          <div className="min-w-0 flex-1">
            <h2
              id={titleId}
              className="text-lg font-semibold text-[var(--text-primary)] truncate text-balance"
            >
              {title}
            </h2>
            {subtitle ? (
              <p className="mt-0.5 text-xs text-[var(--text-secondary)] truncate">
                {subtitle}
              </p>
            ) : null}
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {headerActions}
            <button
              type="button"
              onClick={onClose}
              aria-label={`Close ${title}`}
              className="touch-target min-w-[40px] min-h-[40px] inline-flex items-center justify-center rounded-lg border border-[var(--border-hairline)] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            >
              <IconX className="w-4 h-4" />
            </button>
          </div>
        </header>
        <div className="flex-1 overflow-y-auto px-5 py-5 drawer-scroll">
          {children}
        </div>
      </aside>
    </div>
  );
}
