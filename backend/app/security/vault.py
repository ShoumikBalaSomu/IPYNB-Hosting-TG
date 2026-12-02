"""AES-256-GCM secrets vault with HKDF/PBKDF2 key derivation, AAD binding, rotation, and masking."""

from __future__ import annotations

import base64
from collections.abc import Iterable, Mapping
import os
import re
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_DANGEROUS_ENV_KEYS = frozenset(
    {
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "PYTHONINSPECT",
        "PYTHONSTARTUP",
        "PYTHONPATH",
        "BASH_ENV",
        "ENV",
        "IFS",
        "SHELLOPTS",
    }
)
_ENVELOPE_PREFIX = "v1"
_SALT_BYTES = 16
_NONCE_BYTES = 12  # 96-bit IV recommended for AES-GCM
_KEY_BYTES = 32  # AES-256
_MIN_MASTER_KEY_BYTES = 16
_DEFAULT_PBKDF2_ITERS = 600_000


class VaultError(Exception):
    """Base error for vault validation, encryption, and rotation operations."""


class VaultDecryptionError(VaultError):
    """Raised when ciphertext tampering, wrong AAD, or wrong master key fails GCM auth."""


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def validate_env_key_name(key_name: str) -> str:
    """Validate an environment variable name and reject process-injection keys."""
    if not isinstance(key_name, str) or not _ENV_KEY_RE.match(key_name):
        raise VaultError(
            "Environment key must match ^[A-Za-z_][A-Za-z0-9_]{0,127}$ without spaces or delimiters."
        )
    if key_name.upper() in _DANGEROUS_ENV_KEYS:
        raise VaultError(f"Environment key {key_name!r} is reserved for sandbox process safety.")
    return key_name


def _validate_bot_id(bot_id: str) -> str:
    if not isinstance(bot_id, str) or not bot_id.strip():
        raise VaultError("bot_id must be a non-empty string.")
    if ":" in bot_id or "\x00" in bot_id or any(ch.isspace() for ch in bot_id):
        raise VaultError("bot_id cannot contain ':', whitespace, or null bytes.")
    return bot_id


def _normalize_master_key(master_key: str | bytes) -> bytes:
    if isinstance(master_key, str):
        raw = master_key.encode("utf-8")
    elif isinstance(master_key, (bytes, bytearray)):
        raw = bytes(master_key)
    else:
        raise VaultError("master_key must be str or bytes.")
    if len(raw) < _MIN_MASTER_KEY_BYTES:
        raise VaultError(f"master_key must be at least {_MIN_MASTER_KEY_BYTES} bytes.")
    return raw


def derive_key_hkdf(
    master_key: bytes,
    salt: bytes,
    info: bytes,
    *,
    length: int = _KEY_BYTES,
) -> bytes:
    """Derive a per-record 256-bit AES key using HKDF-SHA256."""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=salt,
        info=info,
    )
    return hkdf.derive(master_key)


def derive_key_pbkdf2(
    master_key: bytes,
    salt: bytes,
    *,
    iterations: int = _DEFAULT_PBKDF2_ITERS,
    length: int = _KEY_BYTES,
) -> bytes:
    """Derive a 256-bit AES key from a passphrase/master key using PBKDF2-HMAC-SHA256."""
    if iterations < 100_000:
        raise VaultError("PBKDF2 iterations must be at least 100,000.")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=length,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(master_key)


def mask_secret(
    value: str,
    *,
    visible_prefix: int = 3,
    visible_suffix: int = 4,
) -> str:
    """Mask a secret string for safe UI/API display (e.g. 'sk-...xxxx')."""
    if not isinstance(value, str) or not value:
        return ""
    if len(value) <= 8:
        return "••••••••"
    if len(value) < visible_prefix + visible_suffix + 4:
        return f"{value[:2]}...{value[-2:]}"
    prefix = value[:visible_prefix] if visible_prefix > 0 else ""
    suffix = value[-visible_suffix:] if visible_suffix > 0 else ""
    return f"{prefix}...{suffix}"


class SecretVault:
    """Authenticated AES-256-GCM vault binding ciphertext to bot_id:key_name via AAD."""

    def __init__(
        self,
        master_key: str | bytes,
        *,
        kdf: Literal["hkdf", "pbkdf2"] = "hkdf",
        pbkdf2_iterations: int = _DEFAULT_PBKDF2_ITERS,
    ) -> None:
        self._master_key = _normalize_master_key(master_key)
        if kdf not in ("hkdf", "pbkdf2"):
            raise VaultError(f"Unsupported KDF {kdf!r}; expected 'hkdf' or 'pbkdf2'.")
        self._kdf = kdf
        self._pbkdf2_iterations = pbkdf2_iterations
        if kdf == "pbkdf2" and pbkdf2_iterations < 100_000:
            raise VaultError("pbkdf2_iterations must be at least 100,000.")

    def _build_aad(self, bot_id: str, key_name: str) -> bytes:
        clean_bot = _validate_bot_id(bot_id)
        clean_key = validate_env_key_name(key_name)
        return f"{clean_bot}:{clean_key}".encode("utf-8")

    def _derive_record_key(self, salt: bytes, aad: bytes) -> bytes:
        if self._kdf == "pbkdf2":
            stretched = derive_key_pbkdf2(
                self._master_key,
                salt,
                iterations=self._pbkdf2_iterations,
                length=_KEY_BYTES,
            )
            return derive_key_hkdf(stretched, salt, b"ipynb-vault-v1|" + aad, length=_KEY_BYTES)
        return derive_key_hkdf(self._master_key, salt, b"ipynb-vault-v1|" + aad, length=_KEY_BYTES)

    def encrypt(self, bot_id: str, key_name: str, plaintext: str) -> str:
        """Encrypt a secret string with AES-256-GCM, random 16B salt, unique 96-bit IV, and AAD."""
        if not isinstance(plaintext, str):
            raise VaultError("Secret plaintext must be a string.")
        aad = self._build_aad(bot_id, key_name)
        salt = os.urandom(_SALT_BYTES)
        nonce = os.urandom(_NONCE_BYTES)
        dek = self._derive_record_key(salt, aad)
        ciphertext = AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), aad)
        return f"{_ENVELOPE_PREFIX}:{_b64e(salt)}:{_b64e(nonce)}:{_b64e(ciphertext)}"

    def decrypt(self, bot_id: str, key_name: str, ciphertext_token: str) -> str:
        """Decrypt and authenticate a vaulted secret using the exact bot_id:key_name AAD."""
        if not isinstance(ciphertext_token, str):
            raise VaultDecryptionError("Ciphertext token must be a string.")
        aad = self._build_aad(bot_id, key_name)
        parts = ciphertext_token.split(":")
        if len(parts) != 4 or parts[0] != _ENVELOPE_PREFIX:
            raise VaultDecryptionError("Malformed encrypted secret envelope.")
        try:
            salt = _b64d(parts[1])
            nonce = _b64d(parts[2])
            ciphertext = _b64d(parts[3])
        except Exception as exc:
            raise VaultDecryptionError("Invalid base64 payload in encrypted secret.") from exc

        if len(salt) != _SALT_BYTES or len(nonce) != _NONCE_BYTES or len(ciphertext) < 16:
            raise VaultDecryptionError("Invalid salt, nonce, or authentication tag length.")

        dek = self._derive_record_key(salt, aad)
        try:
            plaintext = AESGCM(dek).decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise VaultDecryptionError(
                "Secret decryption failed authentication (wrong master key, wrong bot/key AAD, or tampered payload)."
            ) from exc
        return plaintext.decode("utf-8")

    def encrypt_dict(self, bot_id: str, env_map: Mapping[str, str]) -> dict[str, str]:
        """Encrypt a mapping of env var key->plaintext into key->ciphertext_token."""
        return {validate_env_key_name(k): self.encrypt(bot_id, k, v) for k, v in env_map.items()}

    def decrypt_dict(self, bot_id: str, encrypted_map: Mapping[str, str]) -> dict[str, str]:
        """Decrypt a mapping of env var key->ciphertext_token into key->plaintext."""
        return {validate_env_key_name(k): self.decrypt(bot_id, k, v) for k, v in encrypted_map.items()}

    def rotate_token(
        self,
        bot_id: str,
        key_name: str,
        ciphertext_token: str,
        new_vault: SecretVault,
    ) -> str:
        """Re-encrypt a single secret token from this vault's master key to new_vault."""
        plaintext = self.decrypt(bot_id, key_name, ciphertext_token)
        return new_vault.encrypt(bot_id, key_name, plaintext)

    def rotate_master_key(
        self,
        records: Iterable[tuple[str, str, str]],
        new_master_key: str | bytes,
    ) -> list[tuple[str, str, str]]:
        """Rotate a batch of (bot_id, key_name, ciphertext_token) records to a new master key."""
        new_vault = SecretVault(
            new_master_key,
            kdf=self._kdf,
            pbkdf2_iterations=self._pbkdf2_iterations,
        )
        rotated: list[tuple[str, str, str]] = []
        for bot_id, key_name, token in records:
            rotated.append((bot_id, key_name, self.rotate_token(bot_id, key_name, token, new_vault)))
        return rotated
