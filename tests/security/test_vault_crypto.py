"""Security tests for AES-256-GCM vault encryption, AAD binding, rotation, and masking."""

from __future__ import annotations

import secrets

import pytest

from backend.app.security import (
    SecretVault,
    VaultDecryptionError,
    VaultError,
    mask_secret,
    validate_env_key_name,
)


class TestVaultCryptography:
    def test_encrypt_decrypt_unique_nonces_and_aad_binding(self, ephemeral_master_key: str) -> None:
        vault = SecretVault(ephemeral_master_key)
        plaintext = f"test-bot-token-{secrets.token_hex(8)}"

        tok1 = vault.encrypt("bot-alpha", "BOT_TOKEN", plaintext)
        tok2 = vault.encrypt("bot-alpha", "BOT_TOKEN", plaintext)
        assert tok1.startswith("v1:")
        assert tok1 != tok2  # fresh 16B salt + fresh 96-bit IV per encryption

        assert vault.decrypt("bot-alpha", "BOT_TOKEN", tok1) == plaintext
        assert vault.decrypt("bot-alpha", "BOT_TOKEN", tok2) == plaintext

        # AAD binding prevents cross-bot or cross-key ciphertext substitution
        with pytest.raises(VaultDecryptionError):
            vault.decrypt("bot-beta", "BOT_TOKEN", tok1)
        with pytest.raises(VaultDecryptionError):
            vault.decrypt("bot-alpha", "OTHER_TOKEN", tok1)

    def test_tampering_and_wrong_master_key_fail(self, ephemeral_master_key: str) -> None:
        vault = SecretVault(ephemeral_master_key)
        tok = vault.encrypt("bot-1", "API_KEY", "test-secret-payload-value")

        parts = tok.split(":")
        tampered_ct = parts[3][:-2] + ("AA" if parts[3][-2:] != "AA" else "BB")
        tampered = ":".join([parts[0], parts[1], parts[2], tampered_ct])

        with pytest.raises(VaultDecryptionError):
            vault.decrypt("bot-1", "API_KEY", tampered)

        wrong_vault = SecretVault(ephemeral_master_key + "-rotated")
        with pytest.raises(VaultDecryptionError):
            wrong_vault.decrypt("bot-1", "API_KEY", tok)

    def test_pbkdf2_kdf_and_master_key_rotation(self, ephemeral_master_key: str) -> None:
        old_vault = SecretVault(ephemeral_master_key, kdf="pbkdf2", pbkdf2_iterations=120_000)
        new_key = f"test-new-master-{secrets.token_urlsafe(32)}"

        records = [
            ("bot-1", "OPENAI_KEY", old_vault.encrypt("bot-1", "OPENAI_KEY", "test-val-1")),
            ("bot-2", "TG_TOKEN", old_vault.encrypt("bot-2", "TG_TOKEN", "test-val-2")),
        ]
        rotated = old_vault.rotate_master_key(records, new_key)
        assert len(rotated) == 2

        new_vault = SecretVault(new_key, kdf="pbkdf2", pbkdf2_iterations=120_000)
        assert new_vault.decrypt("bot-1", "OPENAI_KEY", rotated[0][2]) == "test-val-1"
        assert new_vault.decrypt("bot-2", "TG_TOKEN", rotated[1][2]) == "test-val-2"

        with pytest.raises(VaultDecryptionError):
            old_vault.decrypt("bot-1", "OPENAI_KEY", rotated[0][2])

    def test_env_key_validation_and_secret_masking(self) -> None:
        assert validate_env_key_name("BOT_API_KEY") == "BOT_API_KEY"
        for bad_key in ("LD_PRELOAD", "PYTHONPATH", "BAD KEY", "FOO=BAR", "123ABC", "A:B"):
            with pytest.raises(VaultError):
                validate_env_key_name(bad_key)

        assert mask_secret("sk-test-demo-12345678") == "sk-...5678"
        assert mask_secret("short") == "••••••••"
        assert mask_secret("") == ""
