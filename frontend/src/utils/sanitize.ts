import DOMPurify from 'dompurify';

/**
 * Sanitizes notebook HTML/Markdown fragments so untrusted .ipynb content
 * cannot execute scripts, inject styles, or open unsafe javascript: links.
 */
export function sanitizeHtmlFragment(dirtyHtml: string): string {
  return DOMPurify.sanitize(dirtyHtml, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: ['script', 'iframe', 'object', 'embed', 'style', 'form', 'svg', 'math'],
    FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover', 'style', 'srcdoc'],
    ALLOW_DATA_ATTR: false,
  });
}

/**
 * Escapes HTML entities and turns lightweight markdown headings, inline code,
 * links, and lists into sanitized HTML without exposing raw script vectors.
 */
export function renderSafeMarkdownHtml(source: string): string {
  const escaped = source
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;');

  const lines = escaped.split('\n');
  const htmlLines: string[] = [];
  let inList = false;

  for (const rawLine of lines) {
    const line = rawLine.trimEnd();
    if (line.startsWith('### ')) {
      if (inList) {
        htmlLines.push('</ul>');
        inList = false;
      }
      htmlLines.push(`<h4 class="text-sm font-semibold mt-2 mb-1">${formatInline(line.slice(4))}</h4>`);
    } else if (line.startsWith('## ')) {
      if (inList) {
        htmlLines.push('</ul>');
        inList = false;
      }
      htmlLines.push(`<h3 class="text-base font-semibold mt-2 mb-1">${formatInline(line.slice(3))}</h3>`);
    } else if (line.startsWith('# ')) {
      if (inList) {
        htmlLines.push('</ul>');
        inList = false;
      }
      htmlLines.push(`<h2 class="text-lg font-semibold mt-2 mb-1">${formatInline(line.slice(2))}</h2>`);
    } else if (line.startsWith('- ') || line.startsWith('* ')) {
      if (!inList) {
        htmlLines.push('<ul class="list-disc pl-5 my-1 space-y-0.5">');
        inList = true;
      }
      htmlLines.push(`<li>${formatInline(line.slice(2))}</li>`);
    } else if (line.trim() === '') {
      if (inList) {
        htmlLines.push('</ul>');
        inList = false;
      }
    } else {
      if (inList) {
        htmlLines.push('</ul>');
        inList = false;
      }
      htmlLines.push(`<p class="my-1">${formatInline(line)}</p>`);
    }
  }

  if (inList) {
    htmlLines.push('</ul>');
  }

  return sanitizeHtmlFragment(htmlLines.join('\n'));
}

function formatInline(text: string): string {
  return text
    .replace(/`([^`]+)`/g, '<code class="px-1 py-0.5 rounded bg-slate-200/70 dark:bg-slate-800 font-mono text-xs">$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer" class="underline text-sky-700 dark:text-sky-400">$1</a>');
}
