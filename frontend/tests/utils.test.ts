import { describe, expect, it, beforeEach } from 'vitest';
import { applyTheme, resolveInitialTheme, getStoredTheme } from '../src/utils/theme';
import {
  formatBytes,
  formatLatency,
  formatMb,
  formatPercent,
  formatRelativeAge,
  formatUptime,
} from '../src/utils/format';
import { renderSafeMarkdownHtml, sanitizeHtmlFragment } from '../src/utils/sanitize';

describe('theme utilities', () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.classList.remove('dark');
  });

  it('persists and applies dark/light theme cleanly', () => {
    expect(getStoredTheme()).toBeNull();
    applyTheme('dark', true);
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(getStoredTheme()).toBe('dark');
    expect(resolveInitialTheme()).toBe('dark');

    applyTheme('light', true);
    expect(document.documentElement.classList.contains('dark')).toBe(false);
    expect(getStoredTheme()).toBe('light');
  });
});

describe('format utilities', () => {
  it('formats metrics and handles null values gracefully', () => {
    expect(formatPercent(null)).toBe('—');
    expect(formatPercent(42.34)).toContain('42.3%');
    expect(formatUptime(99.95)).toContain('99.95%');
    expect(formatBytes(2048)).toContain('KB');
    expect(formatMb(1536)).toContain('GB');
    expect(formatLatency(14.6)).toContain('15');
  });

  it('formats relative timestamps and normalizes timezone-naive ISO strings as UTC', () => {
    const now = 1_700_000_000_000;
    expect(formatRelativeAge(now - 500, now)).toBe('Just now');
    expect(formatRelativeAge(now - 12_000, now)).toBe('12s ago');
    expect(formatRelativeAge(now - 180_000, now)).toBe('3m ago');

    const naiveUtc = '2026-12-02T01:46:31.250';
    const explicitUtc = '2026-12-02T01:46:31.250Z';
    const refNow = Date.parse(explicitUtc) + 15_000;
    expect(formatRelativeAge(naiveUtc, refNow)).toBe('15s ago');
    expect(formatRelativeAge('2026-12-02 01:46:31', refNow)).toBe('15s ago');
  });
});

describe('XSS & notebook sanitization', () => {
  it('strips scripts, event handlers, styles, and javascript URIs', () => {
    const dirty =
      '<img src="x" onerror="alert(1)"><script>alert(2)</script><a href="javascript:alert(3)">click</a><style>body{display:none}</style>';
    const clean = sanitizeHtmlFragment(dirty);
    expect(clean).not.toContain('onerror');
    expect(clean).not.toContain('<script');
    expect(clean).not.toContain('javascript:');
    expect(clean).not.toContain('<style');
  });

  it('renders safe markdown without executing embedded HTML tags', () => {
    const md = '# Bot Header\n- item `code`\n<script>evil()</script>';
    const html = renderSafeMarkdownHtml(md);
    expect(html).toContain('<h2');
    expect(html).toContain('Bot Header');
    expect(html).toContain('<code');
    expect(html).not.toContain('<script>');
  });
});
