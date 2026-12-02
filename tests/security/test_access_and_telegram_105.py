"""Unit tests for per-bot access control and Telegram Bot API 10.5 SDK helpers."""

from __future__ import annotations

import pytest

from worker.telegram_sdk import BotAccessPolicy, TelegramBotAPI105Client, parse_principal_list


def test_access_policy_everyone_with_blocklist() -> None:
    policy = BotAccessPolicy(
        mode="everyone",
        allowed_users=(),
        blocked_users=parse_principal_list("999, @BlockedUser"),
    )
    assert policy.is_allowed(user_id=12345, username="alice") is True
    assert policy.is_allowed(user_id=999, username="alice") is False
    assert policy.is_allowed(user_id=555, username="blockeduser") is False


def test_access_policy_allowlist_and_owner_only() -> None:
    allowlist_policy = BotAccessPolicy(
        mode="allowlist",
        allowed_users=parse_principal_list("1001, @Bob, -100555"),
        blocked_users=parse_principal_list("@Bob"),
    )
    assert allowlist_policy.is_allowed(user_id=1001) is True
    assert allowlist_policy.is_allowed(chat_id=-100555) is True
    assert allowlist_policy.is_allowed(username="bob") is False
    assert allowlist_policy.is_allowed(user_id=2002, username="stranger") is False

    owner_policy = BotAccessPolicy(
        mode="owner_only",
        allowed_users=parse_principal_list("1001, 1002"),
    )
    assert owner_policy.is_allowed(user_id=1001) is True
    assert owner_policy.is_allowed(user_id=1002) is False


def test_telegram_client_token_validation() -> None:
    with pytest.raises(ValueError):
        TelegramBotAPI105Client("not-a-valid-token")
    client = TelegramBotAPI105Client("123456:TEST_SYNTHETIC_PLACEHOLDER")
    assert client is not None
