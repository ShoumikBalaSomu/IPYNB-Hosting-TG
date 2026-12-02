"""Argon2id password hashing, verification, and strength validation utilities."""

from __future__ import annotations

import re
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# OWASP Argon2id baseline parameters (64 MiB memory, 3 iterations, 2 threads)
DEFAULT_TIME_COST = 3
DEFAULT_MEMORY_COST = 65536
DEFAULT_PARALLELISM = 2
DEFAULT_HASH_LEN = 32
DEFAULT_SALT_LEN = 16

_DEFAULT_HASHER = PasswordHasher(
    time_cost=DEFAULT_TIME_COST,
    memory_cost=DEFAULT_MEMORY_COST,
    parallelism=DEFAULT_PARALLELISM,
    hash_len=DEFAULT_HASH_LEN,
    salt_len=DEFAULT_SALT_LEN,
    type=Type.ID,
)

_UPPER_RE = re.compile(r"[A-Z]")
_LOWER_RE = re.compile(r"[a-z]")
_DIGIT_RE = re.compile(r"\d")


def create_password_hasher(
    *,
    time_cost: int = DEFAULT_TIME_COST,
    memory_cost: int = DEFAULT_MEMORY_COST,
    parallelism: int = DEFAULT_PARALLELISM,
    hash_len: int = DEFAULT_HASH_LEN,
    salt_len: int = DEFAULT_SALT_LEN,
) -> PasswordHasher:
    """Create a configured Argon2id PasswordHasher instance."""
    return PasswordHasher(
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=hash_len,
        salt_len=salt_len,
        type=Type.ID,
    )


def validate_password_strength(
    password: str,
    *,
    min_length: int = 8,
    max_length: int = 1024,
    require_complexity: bool = False,
) -> None:
    """Validate password bounds and optional character complexity."""
    if not isinstance(password, str):
        raise ValueError("Password must be a string.")
    if "\x00" in password:
        raise ValueError("Password cannot contain null bytes.")
    if len(password) < min_length:
        raise ValueError(f"Password must be at least {min_length} characters long.")
    if len(password) > max_length:
        raise ValueError(f"Password must not exceed {max_length} characters.")
    if require_complexity:
        missing = []
        if not _UPPER_RE.search(password):
            missing.append("an uppercase letter")
        if not _LOWER_RE.search(password):
            missing.append("a lowercase letter")
        if not _DIGIT_RE.search(password):
            missing.append("a digit")
        if missing:
            raise ValueError(f"Password must include {', '.join(missing)}.")


def hash_password(
    password: str,
    *,
    hasher: PasswordHasher | None = None,
    min_length: int = 1,
    max_length: int = 1024,
) -> str:
    """Hash a password using Argon2id."""
    validate_password_strength(
        password,
        min_length=min_length,
        max_length=max_length,
        require_complexity=False,
    )
    active_hasher = hasher or _DEFAULT_HASHER
    return active_hasher.hash(password)


def verify_password(
    password: str,
    password_hash: str,
    *,
    hasher: PasswordHasher | None = None,
) -> bool:
    """Verify a plaintext password against an Argon2id hash without raising on mismatch."""
    if not isinstance(password, str) or not isinstance(password_hash, str):
        return False
    if not password or not password_hash or "\x00" in password:
        return False
    if not password_hash.startswith("$argon2id$"):
        return False
    active_hasher = hasher or _DEFAULT_HASHER
    try:
        return bool(active_hasher.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError, TypeError, ValueError):
        return False


def needs_rehash(
    password_hash: str,
    *,
    hasher: PasswordHasher | None = None,
) -> bool:
    """Return True when a stored hash should be re-hashed with updated Argon2id parameters."""
    if not isinstance(password_hash, str) or not password_hash.startswith("$argon2id$"):
        return True
    active_hasher = hasher or _DEFAULT_HASHER
    try:
        return bool(active_hasher.check_needs_rehash(password_hash))
    except (InvalidHashError, TypeError, ValueError):
        return True
