import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { ApiClientError, notebooksApi } from '../../api/client';
import type { NotebookVersionResponse } from '../../types/api';
import { formatBytes, formatDateTime } from '../../utils/format';
import { renderSafeMarkdownHtml } from '../../utils/sanitize';
import { ErrorBanner, type StructuredErrorInfo } from '../ErrorBanner';
import { IconAlertTriangle, IconCheckCircle, IconFileCode, IconRefresh, IconUpload } from '../Icons';

interface BotNotebookTabProps {
  botId: string;
  activeVersionId: string | null;
  canOperate: boolean;
  onVersionChanged: () => void;
}

export function BotNotebookTab({
  botId,
  activeVersionId,
  canOperate,
  onVersionChanged,
}: BotNotebookTabProps) {
  const [versions, setVersions] = useState<NotebookVersionResponse[]>([]);
  const [selectedVersion, setSelectedVersion] = useState<NotebookVersionResponse | null>(null);
  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const [newFile, setNewFile] = useState<File | null>(null);
  const [commitMsg, setCommitMsg] = useState('');
  const [uploading, setUploading] = useState(false);
  const [rollingBack, setRollingBack] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<StructuredErrorInfo | null>(null);

  const loadVersionDetail = useCallback(
    async (versionId: string) => {
      setLoadingDetail(true);
      try {
        const detail = await notebooksApi.getVersion(botId, versionId);
        setSelectedVersion(detail);
      } catch (err) {
        if (err instanceof ApiClientError) {
          setError({
            message: err.message,
            explanation: err.explanation,
            traceback: err.traceback ?? undefined,
          });
        }
      } finally {
        setLoadingDetail(false);
      }
    },
    [botId],
  );

  const loadVersions = useCallback(async () => {
    setLoadingList(true);
    setError(null);
    try {
      const list = await notebooksApi.listVersions(botId);
      setVersions(list);
      const targetId = activeVersionId && list.some((v) => v.id === activeVersionId)
        ? activeVersionId
        : list[0]?.id;
      if (targetId) {
        await loadVersionDetail(targetId);
      } else {
        setSelectedVersion(null);
      }
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    } finally {
      setLoadingList(false);
    }
  }, [botId, activeVersionId, loadVersionDetail]);

  useEffect(() => {
    let active = true;
    void notebooksApi
      .listVersions(botId)
      .then(async (list) => {
        if (!active) return;
        setVersions(list);
        setError(null);
        const targetId =
          activeVersionId && list.some((v) => v.id === activeVersionId)
            ? activeVersionId
            : list[0]?.id;
        if (targetId) {
          const detail = await notebooksApi.getVersion(botId, targetId);
          if (active) setSelectedVersion(detail);
        } else {
          setSelectedVersion(null);
        }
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
        if (active) setLoadingList(false);
      });
    return () => {
      active = false;
    };
  }, [botId, activeVersionId]);

  const handleUploadVersion = async (e: FormEvent) => {
    e.preventDefault();
    if (!newFile) return;
    setError(null);
    setNotice(null);
    setUploading(true);
    try {
      const fd = new FormData();
      fd.append('file', newFile);
      fd.append('commit_message', commitMsg.trim() || 'Uploaded new notebook revision');
      const created = await notebooksApi.uploadVersion(botId, fd);
      setNewFile(null);
      setCommitMsg('');
      setNotice(`Uploaded and activated version v${created.version_number}.`);
      onVersionChanged();
      await loadVersions();
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    } finally {
      setUploading(false);
    }
  };

  const handleRollback = async (versionId: string, versionNumber: number) => {
    setError(null);
    setNotice(null);
    setRollingBack(true);
    try {
      await notebooksApi.rollbackVersion(botId, versionId);
      setNotice(`Rolled back active bot revision to v${versionNumber}.`);
      onVersionChanged();
      await loadVersionDetail(versionId);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      }
    } finally {
      setRollingBack(false);
    }
  };

  const riskBadgeClass = (risk: string) => {
    const r = risk.toLowerCase();
    if (r === 'critical' || r === 'high') {
      return 'bg-rose-50 text-rose-800 border-rose-300 dark:bg-rose-950/70 dark:text-rose-200 dark:border-rose-800';
    }
    if (r === 'medium' || r === 'low') {
      return 'bg-amber-50 text-amber-900 border-amber-300 dark:bg-amber-950/70 dark:text-amber-200 dark:border-amber-800';
    }
    return 'bg-emerald-50 text-emerald-800 border-emerald-300 dark:bg-emerald-950/70 dark:text-emerald-200 dark:border-emerald-800';
  };

  return (
    <div className="space-y-5">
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

      {/* Upload new version */}
      {canOperate ? (
        <form
          onSubmit={handleUploadVersion}
          className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4 space-y-3"
        >
          <h3 className="text-sm font-semibold">Deploy New Immutable Version</h3>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label htmlFor="ver-file-input" className="block text-xs font-medium mb-1">
                Updated .ipynb File
              </label>
              <input
                id="ver-file-input"
                type="file"
                accept=".ipynb,application/json"
                onChange={(e) => setNewFile(e.target.files?.[0] ?? null)}
                className="block w-full text-xs text-[var(--text-secondary)] file:mr-2.5 file:py-2 file:px-3 file:rounded-lg file:border file:border-[var(--border-hairline)] file:bg-[var(--bg-surface)] file:text-xs file:font-medium file:text-[var(--text-primary)]"
              />
            </div>
            <div>
              <label htmlFor="ver-commit-msg" className="block text-xs font-medium mb-1">
                Revision Note
              </label>
              <input
                id="ver-commit-msg"
                type="text"
                value={commitMsg}
                onChange={(e) => setCommitMsg(e.target.value)}
                placeholder="Fix reconnect backoff…"
                className="w-full min-h-[38px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs"
              />
            </div>
          </div>
          <button
            type="submit"
            disabled={!newFile || uploading}
            className="touch-target min-h-[38px] px-4 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-xs font-semibold inline-flex items-center gap-1.5 disabled:opacity-50"
          >
            <IconUpload className="w-3.5 h-3.5" />
            <span>{uploading ? 'Uploading Revision…' : 'Upload Version'}</span>
          </button>
        </form>
      ) : null}

      {/* Immutable Version History */}
      <section className="space-y-2.5">
        <h3 className="text-sm font-semibold">Immutable Revision History ({versions.length})</h3>
        {loadingList ? (
          <p className="text-xs text-[var(--text-secondary)]">Loading versions…</p>
        ) : (
          <div className="space-y-2">
            {versions.map((ver) => {
              const isSelected = selectedVersion?.id === ver.id;
              const isActive = activeVersionId === ver.id;
              return (
                <div
                  key={ver.id}
                  className={`rounded-xl border p-3 transition-colors ${
                    isSelected
                      ? 'border-sky-500 bg-sky-50/40 dark:bg-sky-950/30'
                      : 'border-[var(--border-hairline)] bg-[var(--bg-canvas)]'
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 min-w-0">
                      <button
                        type="button"
                        onClick={() => void loadVersionDetail(ver.id)}
                        className="text-xs font-semibold text-sky-800 dark:text-sky-300 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 rounded"
                      >
                        v{ver.version_number} · {ver.filename}
                      </button>
                      {isActive ? (
                        <span className="px-2 py-0.5 rounded-full bg-emerald-100 dark:bg-emerald-950 text-emerald-800 dark:text-emerald-300 text-[10px] font-semibold">
                          Active
                        </span>
                      ) : null}
                      <span
                        className={`px-2 py-0.5 rounded-full border text-[10px] font-semibold uppercase ${riskBadgeClass(
                          ver.ast_risk_level,
                        )}`}
                      >
                        AST: {ver.ast_risk_level} ({ver.ast_findings.length})
                      </span>
                    </div>

                    <div className="flex items-center gap-2">
                      {!isActive && canOperate ? (
                        <button
                          type="button"
                          disabled={rollingBack}
                          onClick={() => void handleRollback(ver.id, ver.version_number)}
                          className="touch-target min-h-[34px] px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:bg-[var(--bg-subtle)] text-xs font-medium inline-flex items-center gap-1"
                        >
                          <IconRefresh className="w-3 h-3" />
                          <span>{rollingBack ? 'Rolling Back…' : `Rollback to v${ver.version_number}`}</span>
                        </button>
                      ) : null}
                    </div>
                  </div>
                  <p className="mt-1 text-[11px] text-[var(--text-secondary)] tabular-nums">
                    {ver.commit_message} · {ver.cell_count} cells · {formatBytes(ver.size_bytes)} ·{' '}
                    <span className="font-mono">{ver.sha256.slice(0, 12)}</span> ·{' '}
                    {formatDateTime(ver.created_at)}
                  </p>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Selected Version AST Findings & Notebook Cells */}
      {selectedVersion ? (
        <section className="space-y-4 pt-2 border-t border-[var(--border-hairline)]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">
              Inspecting v{selectedVersion.version_number} ({selectedVersion.cells?.length ?? 0}{' '}
              cells)
            </h3>
            {selectedVersion.detected_packages.length > 0 ? (
              <p className="text-xs text-[var(--text-secondary)]">
                Packages:{' '}
                <span className="font-mono text-[var(--text-primary)]" translate="no">
                  {selectedVersion.detected_packages.join(', ')}
                </span>
              </p>
            ) : null}
          </div>

          {/* AST Security Findings */}
          {selectedVersion.ast_findings.length === 0 ? (
            <div className="rounded-xl border border-emerald-200 dark:border-emerald-800 bg-emerald-50/50 dark:bg-emerald-950/30 p-3 flex items-center gap-2 text-xs text-emerald-900 dark:text-emerald-200">
              <IconCheckCircle className="w-4 h-4 shrink-0" />
              <span>AST static safety scan passed with zero high/medium/low findings.</span>
            </div>
          ) : (
            <div className="space-y-2">
              <h4 className="text-xs font-semibold text-amber-900 dark:text-amber-300 flex items-center gap-1.5">
                <IconAlertTriangle className="w-4 h-4" />
                <span>AST Static Safety Warnings ({selectedVersion.ast_findings.length})</span>
              </h4>
              {selectedVersion.ast_findings.map((finding, idx) => (
                <div
                  key={`${finding.rule_id}-${idx}`}
                  className="rounded-lg border border-amber-300 dark:border-amber-800 bg-amber-50/70 dark:bg-amber-950/40 p-3 text-xs space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold uppercase text-amber-950 dark:text-amber-200">
                      [{finding.severity}] {finding.rule_id}
                    </span>
                    <span className="font-mono text-[11px] text-amber-800 dark:text-amber-300 tabular-nums">
                      Cell {finding.cell_index ?? '—'}
                      {finding.line ? ` · Line ${finding.line}` : ''}
                    </span>
                  </div>
                  <p className="text-amber-900 dark:text-amber-100">{finding.message}</p>
                  {finding.snippet ? (
                    <pre className="mt-1 p-2 rounded bg-slate-950 text-slate-100 font-mono text-[11px] overflow-x-auto">
                      {finding.snippet}
                    </pre>
                  ) : null}
                </div>
              ))}
            </div>
          )}

          {/* Notebook Cells */}
          {loadingDetail ? (
            <p className="text-xs text-[var(--text-secondary)]">Loading notebook cells…</p>
          ) : (
            <div className="space-y-3">
              {(selectedVersion.cells ?? []).map((cell) => (
                <div
                  key={cell.index}
                  className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] overflow-hidden"
                >
                  <div className="px-3.5 py-2 border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]/70 flex items-center justify-between text-[11px] font-mono text-[var(--text-secondary)] tabular-nums">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
                      <IconFileCode className="w-3.5 h-3.5" />
                      Cell [{cell.index}] · {cell.cell_type}
                    </span>
                    {cell.execution_count !== null ? (
                      <span>In [{cell.execution_count}]</span>
                    ) : null}
                  </div>
                  {cell.cell_type === 'markdown' ? (
                    <div
                      className="p-3.5 text-sm leading-relaxed text-[var(--text-primary)]"
                      dangerouslySetInnerHTML={{
                        __html: renderSafeMarkdownHtml(cell.source),
                      }}
                    />
                  ) : (
                    <pre className="p-3.5 text-xs font-mono leading-relaxed overflow-x-auto bg-slate-950 text-slate-100">
                      <code>{cell.source || '# (empty cell)'}</code>
                    </pre>
                  )}
                  {cell.outputs_summary.length > 0 ? (
                    <div className="px-3.5 py-2 border-t border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[11px] font-mono text-[var(--text-secondary)] space-y-0.5">
                      {cell.outputs_summary.map((out, oIdx) => (
                        <div key={oIdx} className="truncate">
                          {out}
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          )}
        </section>
      ) : null}
    </div>
  );
}
