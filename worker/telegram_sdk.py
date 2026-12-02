"""Per-bot access control guard and Telegram Bot API 10.5 helper SDK.

Hosted `.ipynb` bots can import this module directly to enforce the dashboard's
per-bot access policy (Everyone, Allowlist, Owner Only + Blocklist) and call
Telegram Bot API 10.5 methods (`setMySettings`, `BotFullInfo`, `sendRichMessage`,
`sendWidget`, and ephemeral replies) with zero boilerplate.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Any, Literal

TELEGRAM_API_BASE = "https://api.telegram.org"

AccessMode = Literal["everyone", "allowlist", "owner_only"]
CallbackQueryMode = Literal["default", "auto", "inline"]


def normalize_principal(raw: str) -> str:
    """Normalize a Telegram user ID, chat ID, or @username for consistent matching."""
    cleaned = str(raw).strip()
    if not cleaned:
        return ""
    if cleaned.startswith("@"):
        return "@" + cleaned[1:].strip().lower()
    if cleaned.lstrip("-").isdigit():
        return cleaned
    return "@" + cleaned.lower()


def parse_principal_list(raw: str | list[str] | None) -> tuple[str, ...]:
    """Parse comma/newline-separated or list-based Telegram user/chat identifiers."""
    if raw is None:
        return ()
    items = raw.replace("\n", ",").split(",") if isinstance(raw, str) else list(raw)
    seen: list[str] = []
    for item in items:
        norm = normalize_principal(item)
        if norm and norm not in seen:
            seen.append(norm)
    return tuple(seen)


@dataclass(frozen=True)
class BotAccessPolicy:
    """Runtime access policy synchronized from the hosting server dashboard."""

    mode: AccessMode = "everyone"
    allowed_users: tuple[str, ...] = field(default_factory=tuple)
    blocked_users: tuple[str, ...] = field(default_factory=tuple)
    denied_message: str = "You do not have permission to use this bot."

    @classmethod
    def from_env(cls) -> "BotAccessPolicy":
        """Load the active access policy injected by the hosting supervisor."""
        raw_mode = os.environ.get("BOT_ACCESS_MODE", "everyone").strip().lower()
        mode: AccessMode = (
            raw_mode if raw_mode in ("everyone", "allowlist", "owner_only") else "everyone"  # type: ignore[assignment]
        )
        return cls(
            mode=mode,
            allowed_users=parse_principal_list(os.environ.get("BOT_ALLOWED_USERS", "")),
            blocked_users=parse_principal_list(os.environ.get("BOT_BLOCKED_USERS", "")),
            denied_message=(
                os.environ.get("BOT_ACCESS_DENIED_MESSAGE", "").strip()
                or "You do not have permission to use this bot."
            ),
        )

    def is_allowed(
        self,
        *,
        user_id: int | str | None = None,
        username: str | None = None,
        chat_id: int | str | None = None,
    ) -> bool:
        """Return True if the caller is permitted to interact with this bot."""
        candidates: set[str] = set()
        if user_id is not None and str(user_id).strip():
            candidates.add(normalize_principal(str(user_id)))
        if username is not None and str(username).strip():
            candidates.add(normalize_principal(str(username)))
        if chat_id is not None and str(chat_id).strip():
            candidates.add(normalize_principal(str(chat_id)))

        # Explicit blocklist always takes precedence, even in 'everyone' mode.
        blocked_set = set(self.blocked_users)
        if candidates & blocked_set:
            return False

        if self.mode == "everyone":
            return True

        allowed_set = set(self.allowed_users)
        if not allowed_set:
            return False
        if self.mode == "owner_only":
            # In owner_only mode, only the first configured principal is treated as owner.
            return self.allowed_users[0] in candidates
        return bool(candidates & allowed_set)


def build_aiogram_access_middleware(policy: BotAccessPolicy | None = None) -> Any:
    """Build an aiogram 3.x+ outer middleware enforcing BotAccessPolicy on incoming updates.

    Usage inside a hosted `.ipynb` bot:
        from worker.telegram_sdk import build_aiogram_access_middleware
        dp.update.outer_middleware(build_aiogram_access_middleware())
    """
    active_policy = policy or BotAccessPolicy.from_env()

    async def _access_middleware(handler: Any, event: Any, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        user_id = getattr(user, "id", None)
        username = getattr(user, "username", None)
        chat_id = getattr(chat, "id", None)

        if active_policy.is_allowed(user_id=user_id, username=username, chat_id=chat_id):
            return await handler(event, data)

        # Respond politely without leaking internal policy details.
        cb = getattr(event, "callback_query", None)
        if cb is not None and hasattr(cb, "answer"):
            await cb.answer(active_policy.denied_message[:190], show_alert=True)
            return None
        msg = getattr(event, "message", None)
        if msg is not None and hasattr(msg, "answer"):
            await msg.answer(active_policy.denied_message)
        return None

    return _access_middleware


class TelegramAPIError(RuntimeError):
    """Raised when Telegram Bot API returns ok=false or a network error occurs."""


class TelegramBotAPI105Client:
    """Async HTTP client targeting Telegram Bot API 10.5 endpoints."""

    def __init__(self, bot_token: str, *, timeout_seconds: float = 12.0) -> None:
        cleaned = bot_token.strip()
        if not cleaned or ":" not in cleaned:
            raise ValueError("Invalid Telegram bot token format.")
        self._token = cleaned
        self._timeout = timeout_seconds

    async def _call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        try:
            import httpx
        except ImportError as exc:
            raise TelegramAPIError("httpx is required for TelegramBotAPI105Client.") from exc

        url = f"{TELEGRAM_API_BASE}/bot{self._token}/{method}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False) as client:
                resp = await client.post(url, json=payload or {})
        except Exception as exc:
            raise TelegramAPIError(f"Telegram API request failed: {exc}") from exc

        try:
            body = resp.json()
        except Exception as exc:
            raise TelegramAPIError(f"Telegram API returned non-JSON HTTP {resp.status_code}.") from exc

        if not body.get("ok"):
            desc = body.get("description") or f"HTTP {resp.status_code}"
            raise TelegramAPIError(f"Telegram API error ({body.get('error_code', resp.status_code)}): {desc}")
        return body.get("result")

    async def get_me(self) -> dict[str, Any]:
        """Fetch BotFullInfo (Bot API 10.5) including active_usernames & has_topic_sidebar."""
        result = await self._call("getMe")
        return dict(result or {})

    async def set_my_settings(
        self,
        *,
        can_join_groups: bool | None = None,
        can_read_all_group_messages: bool | None = None,
        supports_inline_queries: bool | None = None,
        has_topics_enabled: bool | None = None,
        has_topic_sidebar: bool | None = None,
        callback_query_mode: CallbackQueryMode | None = None,
    ) -> bool:
        """Call Bot API 10.5 `setMySettings` (omitted fields stay unchanged on Telegram)."""
        payload: dict[str, Any] = {}
        if can_join_groups is not None:
            payload["can_join_groups"] = bool(can_join_groups)
        if can_read_all_group_messages is not None:
            payload["can_read_all_group_messages"] = bool(can_read_all_group_messages)
        if supports_inline_queries is not None:
            payload["supports_inline_queries"] = bool(supports_inline_queries)
        if has_topics_enabled is not None:
            payload["has_topics_enabled"] = bool(has_topics_enabled)
        if has_topic_sidebar is not None:
            # Per Bot API 10.5 spec, has_topic_sidebar only takes effect when has_topics_enabled is True.
            payload["has_topic_sidebar"] = bool(has_topic_sidebar)
        if callback_query_mode is not None:
            if callback_query_mode not in ("default", "auto", "inline"):
                raise ValueError("callback_query_mode must be 'default', 'auto', or 'inline'.")
            payload["callback_query_mode"] = callback_query_mode
        if not payload:
            return True
        return bool(await self._call("setMySettings", payload))

    async def send_rich_message(
        self,
        chat_id: int | str,
        blocks: list[dict[str, Any]],
        *,
        ephemeral_callback_query_id: str | None = None,
    ) -> dict[str, Any]:
        """Send a Bot API 10.2–10.5 RichMessage with optional ephemeral reply parameters."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "rich_message": {"blocks": blocks},
        }
        if ephemeral_callback_query_id:
            payload["ephemeral_message_parameters"] = {
                "callback_query_id": ephemeral_callback_query_id
            }
        return dict(await self._call("sendRichMessage", payload) or {})

    async def send_ephemeral_reply(
        self,
        callback_query_id: str,
        text: str,
        *,
        replace_original: bool = False,
    ) -> dict[str, Any]:
        """Send a Bot API 10.3–10.5 ephemeral reply visible only to the caller."""
        params: dict[str, Any] = {"callback_query_id": callback_query_id}
        if replace_original:
            params["replace_callback_query_message"] = True
        payload: dict[str, Any] = {
            "text": text,
            "ephemeral_message_parameters": params,
        }
        return dict(await self._call("sendMessage", payload) or {})

    async def send_widget(
        self,
        chat_id: int | str,
        *,
        html: str,
        widget_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send an interactive Bot API 10.4–10.5 HTML widget message."""
        payload: dict[str, Any] = {"chat_id": chat_id, "html": html}
        if widget_data is not None:
            payload["data"] = widget_data
        return dict(await self._call("sendWidget", payload) or {})
