import type { BotResponse, NodeResponse } from '../types/api';
import type { BotDrawerTab } from '../utils/urlState';
import type { PendingAction } from './BotsOverviewSection';
import { SlideDrawer } from './SlideDrawer';
import { BotAccessTelegramTab } from './bot-drawer/BotAccessTelegramTab';
import { BotConsoleTab } from './bot-drawer/BotConsoleTab';
import { BotControlTab } from './bot-drawer/BotControlTab';
import { BotEnvTab } from './bot-drawer/BotEnvTab';
import { BotNotebookTab } from './bot-drawer/BotNotebookTab';

interface BotDetailDrawerProps {
  bot: BotResponse | null;
  activeTab: BotDrawerTab;
  nodes: NodeResponse[];
  canOperate: boolean;
  pendingAction?: PendingAction;
  onChangeTab: (tab: BotDrawerTab) => void;
  onClose: () => void;
  onLifecycleAction: (bot: BotResponse, action: 'start' | 'stop' | 'restart') => void;
  onBotUpdated: (updated: BotResponse) => void;
  onBotDeleted: (botId: string) => void;
  onRefreshFleet: () => void;
}

const TABS: Array<{ id: BotDrawerTab; label: string }> = [
  { id: 'control', label: 'Control & Schedule' },
  { id: 'console', label: 'Live Console' },
  { id: 'env', label: 'Encrypted Env Vars' },
  { id: 'notebook', label: 'Cells & Versions' },
  { id: 'telegram', label: 'Access & Telegram 10.5' },
];

export function BotDetailDrawer({
  bot,
  activeTab,
  nodes,
  canOperate,
  pendingAction,
  onChangeTab,
  onClose,
  onLifecycleAction,
  onBotUpdated,
  onBotDeleted,
  onRefreshFleet,
}: BotDetailDrawerProps) {
  return (
    <SlideDrawer
      open={bot !== null}
      title={bot ? bot.name : 'Bot'}
      subtitle={
        bot
          ? `${bot.status} · ${bot.source_type === 'git' ? bot.git_url ?? 'Git' : 'Uploaded .ipynb'}`
          : undefined
      }
      onClose={onClose}
      widthClass="max-w-4xl"
    >
      {bot ? (
        <div className="space-y-5">
          <div
            role="tablist"
            aria-label="Bot management sections"
            className="flex flex-wrap gap-1.5 p-1 rounded-xl bg-[var(--bg-subtle)] border border-[var(--border-hairline)]"
          >
            {TABS.map((t) => {
              const selected = activeTab === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => onChangeTab(t.id)}
                  className={`touch-target min-h-[38px] px-3.5 rounded-lg text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
                    selected
                      ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                      : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {t.label}
                </button>
              );
            })}
          </div>

          {activeTab === 'control' ? (
            <BotControlTab
              key={bot.id}
              bot={bot}
              nodes={nodes}
              canOperate={canOperate}
              pendingAction={pendingAction}
              onLifecycleAction={onLifecycleAction}
              onBotUpdated={onBotUpdated}
              onBotDeleted={onBotDeleted}
            />
          ) : activeTab === 'console' ? (
            <BotConsoleTab key={`console-${bot.id}`} botId={bot.id} />
          ) : activeTab === 'env' ? (
            <BotEnvTab key={`env-${bot.id}`} botId={bot.id} canOperate={canOperate} />
          ) : activeTab === 'telegram' ? (
            <BotAccessTelegramTab
              key={`tg-${bot.id}`}
              bot={bot}
              canOperate={canOperate}
              onBotUpdated={onBotUpdated}
            />
          ) : (
            <BotNotebookTab
              key={`nb-${bot.id}`}
              botId={bot.id}
              activeVersionId={bot.active_version_id}
              canOperate={canOperate}
              onVersionChanged={onRefreshFleet}
            />
          )}
        </div>
      ) : null}
    </SlideDrawer>
  );
}
