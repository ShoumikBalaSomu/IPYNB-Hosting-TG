import { describe, expect, it } from 'vitest';
import { parseAnsiLine } from '../src/utils/ansi';
import { parseNotebookPreview } from '../src/utils/ipynbPreview';

describe('ANSI parser', () => {
  it('parses ANSI color codes into styled segments safely', () => {
    const line = '\x1b[31mError:\x1b[0m failed at line 4';
    const segments = parseAnsiLine(line);
    expect(segments.length).toBe(2);
    expect(segments[0]?.text).toBe('Error:');
    expect(segments[0]?.className).toContain('text-rose-');
    expect(segments[1]?.text).toBe(' failed at line 4');
    expect(segments[1]?.className).toBe('');
  });
});

describe('ipynb client preview', () => {
  it('extracts cells, kernel name, and pip dependencies from valid ipynb JSON', () => {
    const raw = JSON.stringify({
      nbformat: 4,
      nbformat_minor: 5,
      metadata: { kernelspec: { name: 'python3', display_name: 'Python 3' } },
      cells: [
        { cell_type: 'markdown', source: ['# My Bot'] },
        {
          cell_type: 'code',
          source: ['%pip install httpx psutil\n', 'import asyncio\n', 'from fastapi import FastAPI\n'],
        },
      ],
    });
    const preview = parseNotebookPreview(raw);
    expect(preview.valid).toBe(true);
    expect(preview.cellCount).toBe(2);
    expect(preview.codeCellCount).toBe(1);
    expect(preview.markdownCellCount).toBe(1);
    expect(preview.kernelName).toBe('Python 3');
    expect(preview.detectedDependencies).toEqual(['asyncio', 'fastapi']);
    expect(preview.pipCommands).toEqual(['httpx psutil']);
  });

  it('rejects invalid JSON cleanly', () => {
    const preview = parseNotebookPreview('{not-json');
    expect(preview.valid).toBe(false);
    expect(preview.error).toContain('Invalid JSON');
  });
});
