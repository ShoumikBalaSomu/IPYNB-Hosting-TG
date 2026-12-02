import { useEffect, useState } from 'react';
import {
  ApiClientError,
  getBotTelegramInfo,
  updateBotAccess,
  updateBotTelegramSettings,
} from '../../api/client';
import type { BotResponse, TelegramBotInfoResponse } from '../../types/api';

interface BotAccessTelegramTabProps {
  bot: BotResponse;
  canOperate: boolean;
  onBotUpdated: (updated: BotResponse) => void;
}

type AccessMode = 'everyone' | 'allowlist' | 'owner_only';
type CallbackMode = 'default' | 'auto' | 'inline';

function parseList(raw: string): string[] {
  return raw
    .split(/[\n,]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function normalizeMode(raw: string | undefined): AccessMode {
  return raw === 'allowlist' || raw === 'owner_only' ? raw : 'everyone';
}

export function BotAccessTelegramTab({
  bot,
  canOperate,
  onBotUpdated,
}: BotAccessTelegramTabProps) {
  const [accessMode, setAccessMode] = useState<AccessMode>(normalizeMode(bot.access_mode));
  const [allowedText, setAllowedText] = useState((bot.allowed_users ?? []).join(', '));
  const [blockedText, setBlockedText] = useState((bot.blocked_users ?? []).join(', '));
  const [deniedMsg, setDeniedMsg] = useState(
    bot.access_denied_message ?? 'You do not have permission to use this bot.',
  );
  const [savingAccess, setSavingAccess] = useState(false);
  const [accessNotice, setAccessNotice] = useState<string | null>(null);
  const [accessError, setAccessError] = useState<string | null>(null);

  const [tgInfo, setTgInfo] = useState<TelegramBotInfoResponse | null>(null);
  const [loadingTg, setLoadingTg] = useState(true);
  const [canJoinGroups, setCanJoinGroups] = useState(true);
  const [canReadAllGroup, setCanReadAllGroup] = useState(false);
  const [supportsInline, setSupportsInline] = useState(false);
  const [hasTopics, setHasTopics] = useState(false);
  const [hasTopicSidebar, setHasTopicSidebar] = useState(false);
  const [callbackMode, setCallbackMode] = useState<CallbackMode>('default');
  const [savingTg, setSavingTg] = useState(false);
  const [tgNotice, setTgNotice] = useState<string | null>(null);
  const [tgError, setTgError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void getBotTelegramInfo(bot.id)
      .then((info) => {
        if (cancelled) return;
        setTgInfo(info);
        if (info.can_join_groups !== null) setCanJoinGroups(info.can_join_groups);
        if (info.can_read_all_group_messages !== null) {
          setCanReadAllGroup(info.can_read_all_group_messages);
        }
        if (info.supports_inline_queries !== null) setSupportsInline(info.supports_inline_queries);
        if (info.has_topics_enabled !== null) setHasTopics(info.has_topics_enabled);
        if (info.has_topic_sidebar !== null) setHasTopicSidebar(info.has_topic_sidebar);
        setTgError(info.error ?? null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setTgError(
          err instanceof ApiClientError
            ? err.explanation
            : 'Could not fetch Telegram Bot API 10.5 info.',
        );
      })
      .finally(() => {
        if (!cancelled) setLoadingTg(false);
      });
    return () => {
      cancelled = true;
    };
  }, [bot.id]);

  async function handleSaveAccess() {
    setSavingAccess(true);
    setAccessError(null);
    setAccessNotice(null);
    try {
      const updated = await updateBotAccess(bot.id, {
        access_mode: accessMode,
        allowed_users: parseList(allowedText),
        blocked_users: parseList(blockedText),
        access_denied_message: deniedMsg.trim() || 'You do not have permission to use this bot.',
      });
      setAccessMode(normalizeMode(updated.access_mode));
      setAllowedText((updated.allowed_users ?? []).join(', '));
      setBlockedText((updated.blocked_users ?? []).join(', '));
      setDeniedMsg(
        updated.access_denied_message ?? 'You do not have permission to use this bot.',
      );
      onBotUpdated(updated);
      setAccessNotice('Access policy saved. Restart the bot to apply updated runtime env vars.');
    } catch (err: unknown) {
      setAccessError(
        err instanceof ApiClientError
          ? `${err.message} ${err.explanation}`
          : 'Failed to save access policy.',
      );
    } finally {
      setSavingAccess(false);
    }
  }

  async function handleSaveTelegramSettings() {
    setSavingTg(true);
    setTgError(null);
    setTgNotice(null);
    try {
      const updated = await updateBotTelegramSettings(bot.id, {
        can_join_groups: canJoinGroups,
        can_read_all_group_messages: canReadAllGroup,
        supports_inline_queries: supportsInline,
        has_topics_enabled: hasTopics,
        has_topic_sidebar: hasTopics ? hasTopicSidebar : false,
        callback_query_mode: callbackMode,
      });
      setTgInfo(updated);
      setTgNotice('Telegram Bot API 10.5 settings updated live via setMySettings.');
    } catch (err: unknown) {
      setTgError(
        err instanceof ApiClientError
          ? `${err.message} ${err.explanation}`
          : 'Failed to update Telegram settings.',
      );
    } finally {
      setSavingTg(false);
    }
  }

  return (
    <div className="space-y-6">
      <section className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4 space-y-4">
        <div>
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            Who Can Use This Bot
          </h3>
          <p className="text-xs text-[var(--text-secondary)] mt-0.5">
            Control whether everyone can interact with this hosted bot or restrict access to specific
            Telegram user IDs, @usernames, or chat IDs.
          </p>
        </div>

        <div
          className="grid grid-cols-1 sm:grid-cols-3 gap-2"
          role="radiogroup"
          aria-label="Bot access mode"
        >
          {(
            [
              { id: 'everyone', label: 'Everyone (Public)', desc: 'Any user except blocked IDs' },
              { id: 'allowlist', label: 'Specific Users', desc: 'Only listed IDs / @usernames' },
              { id: 'owner_only', label: 'Owner Only', desc: 'Only the first listed owner ID' },
            ] as const
          ).map((opt) => {
            const active = accessMode === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                role="radio"
                aria-checked={active}
                disabled={!canOperate}
                onClick={() => setAccessMode(opt.id)}
                className={`touch-target min-h-[44px] text-left p-3 rounded-lg border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
                  active
                    ? 'border-sky-600 bg-sky-50/80 dark:bg-sky-950/40 text-[var(--text-primary)]'
                    : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-primary)] hover:bg-[var(--bg-canvas)]'
                }`}
              >
                <div className="text-xs font-semibold text-[var(--text-primary)]">{opt.label}</div>
                <div className="text-[11px] text-[var(--text-secondary)] mt-0.5">{opt.desc}</div>
              </button>
            );
          })}
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div className="space-y-1">
            <label
              htmlFor="access-allowed-users"
              className="block text-xs font-medium text-[var(--text-primary)]"
            >
              Allowed Users / Chats (comma-separated)
            </label>
            <textarea
              id="access-allowed-users"
              rows={2}
              disabled={!canOperate}
              value={allowedText}
              onChange={(e) => setAllowedText(e.target.value)}
              placeholder="e.g. 123456789, @alice, -1001987654321"
              className="w-full rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3 py-2 text-xs font-mono text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            />
          </div>

          <div className="space-y-1">
            <label
              htmlFor="access-blocked-users"
              className="block text-xs font-medium text-[var(--text-primary)]"
            >
              Blocked Users / Chats (always denied)
            </label>
            <textarea
              id="access-blocked-users"
              rows={2}
              disabled={!canOperate}
              value={blockedText}
              onChange={(e) => setBlockedText(e.target.value)}
              placeholder="e.g. 999888777, @spammer"
              className="w-full rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3 py-2 text-xs font-mono text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
            />
          </div>
        </div>

        <div className="space-y-1">
          <label
            htmlFor="access-denied-message"
            className="block text-xs font-medium text-[var(--text-primary)]"
          >
            Access Denied Reply Message
          </label>
          <input
            id="access-denied-message"
            type="text"
            disabled={!canOperate}
            value={deniedMsg}
            onChange={(e) => setDeniedMsg(e.target.value)}
            className="w-full min-h-[40px] rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3 py-2 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
          />
        </div>

        {accessError ? (
          <p role="alert" className="text-xs text-rose-700 dark:text-rose-400">
            {accessError}
          </p>
        ) : null}
        {accessNotice ? (
          <p role="status" className="text-xs text-emerald-700 dark:text-emerald-400">
            {accessNotice}
          </p>
        ) : null}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-[11px] text-[var(--text-secondary)]">
            Injected into runtime as{' '}
            <code className="font-mono" translate="no">
              BOT_ACCESS_MODE
            </code>
            ,{' '}
            <code className="font-mono" translate="no">
              BOT_ALLOWED_USERS
            </code>
            , and{' '}
            <code className="font-mono" translate="no">
              BOT_BLOCKED_USERS
            </code>
            .
          </p>
          {canOperate ? (
            <button
              type="button"
              onClick={() => void handleSaveAccess()}
              disabled={savingAccess}
              className="touch-target min-h-[40px] px-4 rounded-lg text-xs font-semibold bg-sky-700 text-white hover:bg-sky-800 disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
            >
              {savingAccess ? 'Saving…' : 'Save Access Policy'}
            </button>
          ) : null}
        </div>
      </section>

      <section className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">
              Telegram Bot API 10.5 Controls (setMySettings)
            </h3>
            <p className="text-xs text-[var(--text-secondary)] mt-0.5">
              Inspect{' '}
              <code className="font-mono" translate="no">
                BotFullInfo
              </code>{' '}
              and configure topics, topic sidebar, privacy, inline, and callback modes live without
              opening @BotFather.
            </p>
          </div>
          {tgInfo?.username ? (
            <span className="px-2.5 py-1 rounded-full text-xs font-mono bg-sky-50 dark:bg-sky-950/60 text-sky-800 dark:text-sky-300 border border-sky-200 dark:border-sky-800">
              @{tgInfo.username}
            </span>
          ) : null}
        </div>

        {loadingTg ? (
          <p className="text-xs text-[var(--text-secondary)]">
            Checking vaulted TELEGRAM_BOT_TOKEN…
          </p>
        ) : !tgInfo?.configured ? (
          <div className="rounded-lg border border-dashed border-[var(--border-hairline)] p-3 text-xs text-[var(--text-secondary)]">
            Store{' '}
            <code className="font-mono" translate="no">
              TELEGRAM_BOT_TOKEN
            </code>{' '}
            (or{' '}
            <code className="font-mono" translate="no">
              BOT_TOKEN
            </code>
            ) in the <strong>Encrypted Env Vars</strong> tab to enable live Telegram Bot API 10.5
            controls.
          </div>
        ) : (
          <div className="space-y-3">
            {tgInfo.active_usernames.length > 0 ? (
              <p className="text-xs text-[var(--text-secondary)]">
                Active usernames:{' '}
                <span className="font-mono">{tgInfo.active_usernames.join(', ')}</span>
              </p>
            ) : null}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
              <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[var(--bg-subtle)] text-[var(--text-primary)]">
                <input
                  type="checkbox"
                  disabled={!canOperate}
                  checked={canJoinGroups}
                  onChange={(e) => setCanJoinGroups(e.target.checked)}
                />
                <span>Allow joining groups</span>
              </label>
              <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[var(--bg-subtle)] text-[var(--text-primary)]">
                <input
                  type="checkbox"
                  disabled={!canOperate}
                  checked={canReadAllGroup}
                  onChange={(e) => setCanReadAllGroup(e.target.checked)}
                />
                <span>Read all group messages (privacy off)</span>
              </label>
              <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[var(--bg-subtle)] text-[var(--text-primary)]">
                <input
                  type="checkbox"
                  disabled={!canOperate}
                  checked={supportsInline}
                  onChange={(e) => setSupportsInline(e.target.checked)}
                />
                <span>Inline query mode</span>
              </label>
              <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[var(--bg-subtle)] text-[var(--text-primary)]">
                <input
                  type="checkbox"
                  disabled={!canOperate}
                  checked={hasTopics}
                  onChange={(e) => {
                    setHasTopics(e.target.checked);
                    if (!e.target.checked) setHasTopicSidebar(false);
                  }}
                />
                <span>Private chat forum topics</span>
              </label>
              <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[var(--bg-subtle)] text-[var(--text-primary)]">
                <input
                  type="checkbox"
                  disabled={!canOperate || !hasTopics}
                  checked={hasTopics && hasTopicSidebar}
                  onChange={(e) => setHasTopicSidebar(e.target.checked)}
                />
                <span>Show topic sidebar (requires topics)</span>
              </label>
              <label
                htmlFor="tg-callback-mode"
                className="flex items-center justify-between gap-2 p-2.5 rounded-lg bg-[var(--bg-subtle)] text-[var(--text-primary)]"
              >
                <span>Callback query mode</span>
                <select
                  id="tg-callback-mode"
                  disabled={!canOperate}
                  value={callbackMode}
                  onChange={(e) => setCallbackMode(e.target.value as CallbackMode)}
                  className="rounded border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2 py-1 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600"
                >
                  <option value="default">default</option>
                  <option value="auto">auto</option>
                  <option value="inline">inline</option>
                </select>
              </label>
            </div>

            {tgError ? (
              <p role="alert" className="text-xs text-rose-700 dark:text-rose-400">
                {tgError}
              </p>
            ) : null}
            {tgNotice ? (
              <p role="status" className="text-xs text-emerald-700 dark:text-emerald-400">
                {tgNotice}
              </p>
            ) : null}

            {canOperate ? (
              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() => void handleSaveTelegramSettings()}
                  disabled={savingTg}
                  className="touch-target min-h-[40px] px-4 rounded-lg text-xs font-semibold bg-sky-700 text-white hover:bg-sky-800 disabled:opacity-55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
                >
                  {savingTg ? 'Updating Telegram…' : 'Save to Telegram (Bot API 10.5)'}
                </button>
              </div>
            ) : null}
          </div>
        )}
      </section>
    </div>
  );
}
