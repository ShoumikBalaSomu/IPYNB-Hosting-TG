import { useEffect, useId, useState, type DragEvent, type FormEvent } from 'react';
import { ApiClientError, botsApi } from '../api/client';
import type { BotResponse, NodeResponse } from '../types/api';
import { parseNotebookPreview, type NotebookPreview } from '../utils/ipynbPreview';
import { ErrorBanner, type StructuredErrorInfo } from './ErrorBanner';
import { IconFileCode, IconUpload, IconX } from './Icons';

interface ImportBotModalProps {
  open: boolean;
  nodes: NodeResponse[];
  onClose: () => void;
  onImported: (bot: BotResponse) => void;
}

export function ImportBotModal(props: ImportBotModalProps) {
  if (!props.open) return null;
  return <ImportBotModalBody {...props} />;
}

function ImportBotModalBody({
  nodes,
  onClose,
  onImported,
}: ImportBotModalProps) {
  const [tab, setTab] = useState<'upload' | 'git'>('upload');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [preferredNodeId, setPreferredNodeId] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [requirementsFile, setRequirementsFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<NotebookPreview | null>(null);
  const [isDragging, setIsDragging] = useState(false);

  const [gitUrl, setGitUrl] = useState('');
  const [gitBranch, setGitBranch] = useState('');
  const [gitSubpath, setGitSubpath] = useState('');

  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<StructuredErrorInfo | null>(null);

  const titleId = useId();
  const fileInputId = useId();
  const reqInputId = useId();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isSubmitting) {
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isSubmitting, onClose]);

  const handleSelectedFile = async (selected: File | null) => {
    setFile(selected);
    setError(null);
    if (!selected) {
      setPreview(null);
      return;
    }
    if (!name.trim()) {
      setName(selected.name.replace(/\.ipynb$/i, ''));
    }
    try {
      const text = await selected.text();
      setPreview(parseNotebookPreview(text));
    } catch {
      setPreview({
        valid: false,
        error: 'Unable to read selected file.',
        cellCount: 0,
        codeCellCount: 0,
        markdownCellCount: 0,
        kernelName: 'unknown',
        detectedDependencies: [],
        pipCommands: [],
      });
    }
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    const dropped = e.dataTransfer.files[0] ?? null;
    if (dropped) {
      void handleSelectedFile(dropped);
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsSubmitting(true);
    try {
      let created: BotResponse;
      if (tab === 'upload') {
        if (!file) {
          setError({
            message: 'Select a .ipynb notebook file before uploading.',
            explanation: 'Drag and drop a notebook or browse from disk.',
          });
          setIsSubmitting(false);
          return;
        }
        const formData = new FormData();
        formData.append('file', file);
        if (name.trim()) formData.append('name', name.trim());
        if (description.trim()) formData.append('description', description.trim());
        if (preferredNodeId) formData.append('preferred_node_id', preferredNodeId);
        if (requirementsFile) formData.append('requirements_file', requirementsFile);
        created = await botsApi.upload(formData);
      } else {
        created = await botsApi.importGit({
          name: name.trim(),
          description: description.trim() || undefined,
          git_url: gitUrl.trim(),
          git_branch: gitBranch.trim() || undefined,
          git_subpath: gitSubpath.trim() || undefined,
          preferred_node_id: preferredNodeId || undefined,
        });
      }
      onImported(created);
      onClose();
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError({
          message: err.message,
          explanation: err.explanation,
          traceback: err.traceback ?? undefined,
        });
      } else {
        setError({
          message: 'Import failed unexpectedly.',
          explanation: 'Check network connectivity and retry.',
        });
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/60 backdrop-blur-[2px] drawer-scroll"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
    >
      <div className="w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] shadow-2xl p-6 drawer-scroll">
        <div className="flex items-start justify-between gap-4 mb-5">
          <div>
            <h2 id={titleId} className="text-lg font-semibold text-balance">
              Import Notebook Bot
            </h2>
            <p className="text-xs text-[var(--text-secondary)]">
              Upload a local `.ipynb` file or clone an HTTPS Git repository with AST safety scanning
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isSubmitting}
            aria-label="Close import modal"
            className="touch-target min-w-[40px] min-h-[40px] inline-flex items-center justify-center rounded-lg border border-[var(--border-hairline)] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          >
            <IconX className="w-4 h-4" />
          </button>
        </div>

        <div
          role="tablist"
          aria-label="Import source"
          className="grid grid-cols-2 gap-1 p-1 rounded-lg bg-[var(--bg-subtle)] border border-[var(--border-hairline)] mb-5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'upload'}
            onClick={() => {
              setTab('upload');
              setError(null);
            }}
            className={`min-h-[40px] rounded-md text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
              tab === 'upload'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            Upload .ipynb File
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'git'}
            onClick={() => {
              setTab('git');
              setError(null);
            }}
            className={`min-h-[40px] rounded-md text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
              tab === 'git'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            Import Git URL
          </button>
        </div>

        {error ? (
          <div className="mb-4">
            <ErrorBanner error={error} onDismiss={() => setError(null)} />
          </div>
        ) : null}

        <form onSubmit={handleSubmit} className="space-y-4">
          {tab === 'upload' ? (
            <div className="space-y-4">
              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  setIsDragging(true);
                }}
                onDragLeave={() => setIsDragging(false)}
                onDrop={handleDrop}
                className={`rounded-xl border-2 border-dashed p-5 text-center transition-colors ${
                  isDragging
                    ? 'border-sky-600 bg-sky-50/60 dark:bg-sky-950/30'
                    : 'border-[var(--border-hairline)] bg-[var(--bg-canvas)]'
                }`}
              >
                <IconUpload className="w-6 h-6 mx-auto text-sky-700 dark:text-sky-400" />
                <p className="mt-2 text-sm font-medium">
                  {file ? file.name : 'Drag and drop a .ipynb notebook here'}
                </p>
                <p className="mt-1 text-xs text-[var(--text-secondary)]">
                  Max 10&nbsp;MB nbformat v4/v5 notebook JSON
                </p>
                <label
                  htmlFor={fileInputId}
                  className="mt-3 inline-flex items-center justify-center min-h-[40px] px-4 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-xs font-semibold cursor-pointer hover:bg-[var(--bg-subtle)] focus-within:ring-2 focus-within:ring-sky-600"
                >
                  <span>Choose .ipynb File</span>
                  <input
                    id={fileInputId}
                    name="notebookFile"
                    type="file"
                    accept=".ipynb,application/json"
                    onChange={(e) => {
                      const f = e.target.files?.[0] ?? null;
                      void handleSelectedFile(f);
                    }}
                    className="sr-only"
                  />
                </label>
              </div>

              {preview ? (
                <div
                  className={`rounded-xl border p-3.5 text-xs ${
                    preview.valid
                      ? 'border-sky-200 dark:border-sky-800 bg-sky-50/50 dark:bg-sky-950/30'
                      : 'border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/40'
                  }`}
                >
                  {preview.valid ? (
                    <div className="space-y-1.5">
                      <div className="flex items-center gap-2 font-semibold text-sky-900 dark:text-sky-200">
                        <IconFileCode className="w-4 h-4 shrink-0" />
                        <span>
                          Client Preview: {preview.cellCount} cells ({preview.codeCellCount} code,{' '}
                          {preview.markdownCellCount} markdown) · Kernel {preview.kernelName}
                        </span>
                      </div>
                      <p className="text-[var(--text-secondary)]">
                        Detected imports:{' '}
                        <span className="font-mono text-[var(--text-primary)]" translate="no">
                          {preview.detectedDependencies.length > 0
                            ? preview.detectedDependencies.join(', ')
                            : 'stdlib only'}
                        </span>
                      </p>
                      {preview.pipCommands.length > 0 ? (
                        <p className="text-[var(--text-secondary)]">
                          Inline pip specs:{' '}
                          <span className="font-mono text-[var(--text-primary)]" translate="no">
                            {preview.pipCommands.join(' | ')}
                          </span>
                        </p>
                      ) : null}
                    </div>
                  ) : (
                    <p className="text-rose-800 dark:text-rose-200 font-medium">
                      {preview.error}
                    </p>
                  )}
                </div>
              ) : null}

              <div>
                <label
                  htmlFor={reqInputId}
                  className="block text-xs font-medium text-[var(--text-secondary)] mb-1"
                >
                  Optional requirements.txt
                </label>
                <input
                  id={reqInputId}
                  name="requirementsFile"
                  type="file"
                  accept=".txt"
                  onChange={(e) => setRequirementsFile(e.target.files?.[0] ?? null)}
                  className="block w-full text-xs text-[var(--text-secondary)] file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border file:border-[var(--border-hairline)] file:bg-[var(--bg-canvas)] file:text-xs file:font-medium file:text-[var(--text-primary)] hover:file:bg-[var(--bg-subtle)]"
                />
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              <div>
                <label htmlFor="import-git-url" className="block text-sm font-medium mb-1">
                  HTTPS Git Repository URL
                </label>
                <input
                  id="import-git-url"
                  name="gitUrl"
                  type="url"
                  required
                  autoComplete="off"
                  spellCheck={false}
                  value={gitUrl}
                  onChange={(e) => setGitUrl(e.target.value)}
                  placeholder="https://github.com/org/notebook-bot.git…"
                  className="w-full min-h-[40px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                />
                <p className="mt-1 text-[11px] text-[var(--text-secondary)]">
                  SSRF-guarded: private IP ranges, loopback, and credential-bearing URLs are blocked.
                </p>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="import-git-branch" className="block text-xs font-medium mb-1">
                    Branch (optional)
                  </label>
                  <input
                    id="import-git-branch"
                    name="gitBranch"
                    type="text"
                    autoComplete="off"
                    spellCheck={false}
                    value={gitBranch}
                    onChange={(e) => setGitBranch(e.target.value)}
                    placeholder="main…"
                    className="w-full min-h-[40px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                  />
                </div>
                <div>
                  <label htmlFor="import-git-subpath" className="block text-xs font-medium mb-1">
                    Notebook Path (optional)
                  </label>
                  <input
                    id="import-git-subpath"
                    name="gitSubpath"
                    type="text"
                    autoComplete="off"
                    spellCheck={false}
                    value={gitSubpath}
                    onChange={(e) => setGitSubpath(e.target.value)}
                    placeholder="bots/monitor.ipynb…"
                    className="w-full min-h-[40px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                  />
                </div>
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label htmlFor="import-bot-name" className="block text-sm font-medium mb-1">
                Bot Name
              </label>
              <input
                id="import-bot-name"
                name="botName"
                type="text"
                required={tab === 'git'}
                autoComplete="off"
                spellCheck={false}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="heartbeat_bot…"
                className="w-full min-h-[40px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
              />
            </div>

            <div>
              <label htmlFor="import-preferred-node" className="block text-sm font-medium mb-1">
                Preferred Worker Node
              </label>
              <select
                id="import-preferred-node"
                name="preferredNode"
                value={preferredNodeId}
                onChange={(e) => setPreferredNodeId(e.target.value)}
                className="w-full min-h-[40px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-sm text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
              >
                <option value="">Auto-select healthiest node</option>
                {nodes.map((node) => (
                  <option key={node.id} value={node.id}>
                    {node.name} ({node.provider} · {node.status})
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div>
            <label htmlFor="import-bot-desc" className="block text-xs font-medium mb-1">
              Description (optional)
            </label>
            <input
              id="import-bot-desc"
              name="botDescription"
              type="text"
              autoComplete="off"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Polls API alerts and posts to Telegram…"
              className="w-full min-h-[40px] px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            />
          </div>

          <div className="flex items-center justify-end gap-2.5 pt-2">
            <button
              type="button"
              onClick={onClose}
              disabled={isSubmitting}
              className="touch-target min-h-[40px] px-4 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-sm font-medium hover:bg-[var(--bg-subtle)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={isSubmitting || (tab === 'upload' && preview !== null && !preview.valid)}
              className="touch-target min-h-[42px] px-5 rounded-lg bg-sky-700 hover:bg-sky-800 text-white text-sm font-semibold disabled:opacity-55 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
            >
              {isSubmitting ? 'Importing…' : tab === 'upload' ? 'Upload & Scan Bot' : 'Import From Git'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
