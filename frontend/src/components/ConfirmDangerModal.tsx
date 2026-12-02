import { useEffect, useId, useState, type FormEvent } from 'react';
import { IconAlertTriangle, IconX } from './Icons';

interface ConfirmDangerModalProps {
  open: boolean;
  title: string;
  description: string;
  expectedPhrase: string;
  confirmLabel: string;
  isSubmitting?: boolean;
  errorMessage?: string | null;
  onCancel: () => void;
  onConfirm: () => Promise<void> | void;
}

export function ConfirmDangerModal(props: ConfirmDangerModalProps) {
  if (!props.open) return null;
  return <ConfirmDangerModalBody {...props} />;
}

function ConfirmDangerModalBody({
  title,
  description,
  expectedPhrase,
  confirmLabel,
  isSubmitting = false,
  errorMessage = null,
  onCancel,
  onConfirm,
}: ConfirmDangerModalProps) {
  const [typed, setTyped] = useState('');
  const titleId = useId();
  const inputId = useId();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isSubmitting) {
        onCancel();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isSubmitting, onCancel]);

  const isMatched = typed.trim() === expectedPhrase;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!isMatched || isSubmitting) return;
    await onConfirm();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/60 backdrop-blur-[2px] drawer-scroll"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
    >
      <div className="w-full max-w-md rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] shadow-xl p-6">
        <div className="flex items-start justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-lg bg-rose-50 dark:bg-rose-950/70 border border-rose-200 dark:border-rose-800 flex items-center justify-center text-rose-700 dark:text-rose-300 shrink-0">
              <IconAlertTriangle className="w-5 h-5" />
            </div>
            <h2
              id={titleId}
              className="text-base font-semibold text-[var(--text-primary)] text-balance"
            >
              {title}
            </h2>
          </div>
          <button
            type="button"
            onClick={onCancel}
            disabled={isSubmitting}
            aria-label="Close confirmation dialog"
            className="touch-target min-w-[40px] min-h-[40px] inline-flex items-center justify-center rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          >
            <IconX className="w-4 h-4" />
          </button>
        </div>

        <p className="mt-3 text-sm text-[var(--text-secondary)] leading-relaxed">
          {description}
        </p>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          <div>
            <label
              htmlFor={inputId}
              className="block text-sm font-medium text-[var(--text-primary)] mb-1.5"
            >
              Type{' '}
              <code
                translate="no"
                className="px-1.5 py-0.5 rounded bg-rose-50 dark:bg-rose-950/80 text-rose-800 dark:text-rose-200 font-mono text-xs border border-rose-200 dark:border-rose-800"
              >
                {expectedPhrase}
              </code>{' '}
              to enable confirmation
            </label>
            <input
              id={inputId}
              name="confirmPhrase"
              type="text"
              autoComplete="off"
              spellCheck={false}
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              placeholder={`${expectedPhrase}…`}
              disabled={isSubmitting}
              className="w-full min-h-[42px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-[var(--text-primary)] font-mono text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-600"
            />
          </div>

          {errorMessage ? (
            <div
              role="alert"
              className="rounded-lg border border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/60 px-3 py-2 text-xs text-rose-800 dark:text-rose-200"
            >
              {errorMessage}
            </div>
          ) : null}

          <div className="flex items-center justify-end gap-2.5 pt-2">
            <button
              type="button"
              onClick={onCancel}
              disabled={isSubmitting}
              className="touch-target min-h-[40px] px-4 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-sm font-medium text-[var(--text-primary)] hover:bg-[var(--bg-subtle)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={!isMatched || isSubmitting}
              className="touch-target min-h-[40px] px-4 rounded-lg bg-rose-700 text-white text-sm font-medium hover:bg-rose-800 disabled:opacity-45 disabled:cursor-not-allowed transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-500 focus-visible:ring-offset-2"
            >
              {isSubmitting ? 'Executing…' : confirmLabel}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
