export interface NotebookPreview {
  valid: boolean;
  error?: string;
  cellCount: number;
  codeCellCount: number;
  markdownCellCount: number;
  kernelName: string;
  detectedDependencies: string[];
  pipCommands: string[];
}

const IMPORT_RE = /^\s*(?:from\s+([a-zA-Z_][a-zA-Z0-9_]*)|import\s+([a-zA-Z_][a-zA-Z0-9_]*))/gm;
const PIP_RE = /^\s*(?:%pip|!pip)\s+install\s+(.+)$/gm;

function normalizeCellSource(source: unknown): string {
  if (Array.isArray(source)) {
    return source.map((s) => String(s)).join('');
  }
  if (typeof source === 'string') {
    return source;
  }
  return '';
}

export function parseNotebookPreview(rawJson: string): NotebookPreview {
  if (rawJson.length > 25 * 1024 * 1024) {
    return {
      valid: false,
      error: 'Notebook exceeds 25 MB client preview limit.',
      cellCount: 0,
      codeCellCount: 0,
      markdownCellCount: 0,
      kernelName: 'unknown',
      detectedDependencies: [],
      pipCommands: [],
    };
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(rawJson);
  } catch {
    return {
      valid: false,
      error: 'Invalid JSON syntax. Please select a valid .ipynb notebook file.',
      cellCount: 0,
      codeCellCount: 0,
      markdownCellCount: 0,
      kernelName: 'unknown',
      detectedDependencies: [],
      pipCommands: [],
    };
  }

  if (
    !parsed ||
    typeof parsed !== 'object' ||
    !Array.isArray((parsed as { cells?: unknown }).cells)
  ) {
    return {
      valid: false,
      error: 'Missing notebook "cells" array (expected nbformat v4/v5).',
      cellCount: 0,
      codeCellCount: 0,
      markdownCellCount: 0,
      kernelName: 'unknown',
      detectedDependencies: [],
      pipCommands: [],
    };
  }

  const nb = parsed as {
    cells: Array<{ cell_type?: string; source?: unknown }>;
    metadata?: { kernelspec?: { name?: string; display_name?: string } };
  };

  let codeCellCount = 0;
  let markdownCellCount = 0;
  const imports = new Set<string>();
  const pipCommands: string[] = [];

  for (const cell of nb.cells) {
    if (cell.cell_type === 'code') {
      codeCellCount += 1;
      const src = normalizeCellSource(cell.source);
      IMPORT_RE.lastIndex = 0;
      let match: RegExpExecArray | null = IMPORT_RE.exec(src);
      while (match !== null) {
        const pkg = match[1] ?? match[2];
        if (pkg) imports.add(pkg);
        match = IMPORT_RE.exec(src);
      }
      PIP_RE.lastIndex = 0;
      let pipMatch: RegExpExecArray | null = PIP_RE.exec(src);
      while (pipMatch !== null) {
        if (pipMatch[1]) {
          pipCommands.push(pipMatch[1].trim());
        }
        pipMatch = PIP_RE.exec(src);
      }
    } else if (cell.cell_type === 'markdown') {
      markdownCellCount += 1;
    }
  }

  const kernelName =
    nb.metadata?.kernelspec?.display_name ??
    nb.metadata?.kernelspec?.name ??
    'python3';

  return {
    valid: true,
    cellCount: nb.cells.length,
    codeCellCount,
    markdownCellCount,
    kernelName,
    detectedDependencies: Array.from(imports).sort(),
    pipCommands,
  };
}
