export type BotDrawerTab = 'control' | 'console' | 'env' | 'notebook' | 'telegram';
export type GlobalDrawer = 'nodes' | 'security' | 'import' | null;

export interface DashboardUrlState {
  botId: string | null;
  tab: BotDrawerTab;
  drawer: GlobalDrawer;
  q: string;
}

const VALID_TABS: ReadonlySet<string> = new Set(['control', 'console', 'env', 'notebook', 'telegram']);
const VALID_DRAWERS: ReadonlySet<string> = new Set(['nodes', 'security', 'import']);

export function readUrlState(): DashboardUrlState {
  if (typeof window === 'undefined') {
    return { botId: null, tab: 'control', drawer: null, q: '' };
  }
  const params = new URLSearchParams(window.location.search);
  const botId = params.get('bot');
  const rawTab = params.get('tab') ?? 'control';
  const rawDrawer = params.get('panel');
  const q = params.get('q') ?? '';
  return {
    botId: botId && botId.trim() !== '' ? botId : null,
    tab: VALID_TABS.has(rawTab) ? (rawTab as BotDrawerTab) : 'control',
    drawer: rawDrawer && VALID_DRAWERS.has(rawDrawer) ? (rawDrawer as GlobalDrawer) : null,
    q,
  };
}

export function writeUrlState(next: DashboardUrlState): void {
  if (typeof window === 'undefined') return;
  const params = new URLSearchParams();
  if (next.botId) {
    params.set('bot', next.botId);
    params.set('tab', next.tab);
  }
  if (next.drawer) {
    params.set('panel', next.drawer);
  }
  if (next.q.trim() !== '') {
    params.set('q', next.q.trim());
  }
  const query = params.toString();
  const target = `${window.location.pathname}${query ? `?${query}` : ''}${window.location.hash}`;
  window.history.replaceState(null, '', target);
}
