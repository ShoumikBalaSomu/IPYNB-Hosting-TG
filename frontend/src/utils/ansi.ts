export interface AnsiSegment {
  text: string;
  className: string;
}

const ANSI_CODE_CLASS: Record<string, string> = {
  '30': 'text-slate-600 dark:text-slate-400',
  '31': 'text-rose-600 dark:text-rose-400',
  '32': 'text-emerald-600 dark:text-emerald-400',
  '33': 'text-amber-600 dark:text-amber-300',
  '34': 'text-sky-600 dark:text-sky-400',
  '35': 'text-violet-600 dark:text-violet-400',
  '36': 'text-cyan-600 dark:text-cyan-400',
  '37': 'text-slate-800 dark:text-slate-200',
  '90': 'text-slate-500 dark:text-slate-400',
  '91': 'text-rose-500 dark:text-rose-300',
  '92': 'text-emerald-500 dark:text-emerald-300',
  '93': 'text-amber-500 dark:text-amber-200',
  '94': 'text-sky-500 dark:text-sky-300',
};

const ANSI_ESCAPE_PATTERN = new RegExp(`${String.fromCharCode(27)}\\[([0-9;]*)m`, 'g');

export function parseAnsiLine(line: string): AnsiSegment[] {
  const segments: AnsiSegment[] = [];
  let lastIdx = 0;
  let activeClass = '';
  ANSI_ESCAPE_PATTERN.lastIndex = 0;

  let match: RegExpExecArray | null = ANSI_ESCAPE_PATTERN.exec(line);
  while (match !== null) {
    if (match.index > lastIdx) {
      segments.push({
        text: line.slice(lastIdx, match.index),
        className: activeClass,
      });
    }
    const codes = (match[1] ?? '').split(';');
    for (const code of codes) {
      if (code === '' || code === '0') {
        activeClass = '';
      } else if (code === '1') {
        activeClass = `${activeClass} font-semibold`.trim();
      } else if (ANSI_CODE_CLASS[code]) {
        activeClass = ANSI_CODE_CLASS[code];
      }
    }
    lastIdx = ANSI_ESCAPE_PATTERN.lastIndex;
    match = ANSI_ESCAPE_PATTERN.exec(line);
  }

  if (lastIdx < line.length) {
    segments.push({
      text: line.slice(lastIdx),
      className: activeClass,
    });
  }

  return segments.length > 0 ? segments : [{ text: line, className: '' }];
}
