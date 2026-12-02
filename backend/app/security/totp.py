"""Optional TOTP 2FA secret generation, QR provisioning, verification, and backup codes."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import io
import re
import secrets

from pydantic import BaseModel, Field
import pyotp
import qrcode
import qrcode.image.svg

from .password import hash_password, verify_password

# Unambiguous uppercase alphanumeric set (excludes 0/O, 1/I/L)
_BACKUP_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_CODE_CLEAN_RE = re.compile(r"[\s-]+")


class TOTPVerificationResult(BaseModel):
    """Outcome of verifying a 6-digit TOTP token with optional replay protection."""

    valid: bool
    timestep: int | None = None
    reason: str | None = None


class BackupCodeVerificationResult(BaseModel):
    """Outcome of verifying a single-use backup recovery code."""

    valid: bool
    matched_index: int | None = None
    remaining_hashes: list[str] = Field(default_factory=list)


def generate_totp_secret(length: int = 32) -> str:
    """Generate a high-entropy Base32 TOTP secret (160 bits at length=32)."""
    if length < 16 or length > 128:
        raise ValueError("TOTP secret length must be between 16 and 128 Base32 characters.")
    return pyotp.random_base32(length=length)


def get_provisioning_uri(
    secret: str,
    account_name: str,
    *,
    issuer: str = "IPYNB-Hosting-Server",
) -> str:
    """Build an otpauth:// URI compatible with standard authenticator apps."""
    if not secret or not account_name:
        raise ValueError("Both secret and account_name are required.")
    totp = pyotp.TOTP(secret)
    return totp.provisioning_uri(name=account_name, issuer_name=issuer)


def generate_totp_qr_svg(provisioning_uri: str) -> str:
    """Render an otpauth:// provisioning URI as an SVG string (no Pillow required)."""
    if not provisioning_uri.startswith("otpauth://"):
        raise ValueError("Provisioning URI must start with 'otpauth://'.")
    img = qrcode.make(provisioning_uri, image_factory=qrcode.image.svg.SvgPathImage)
    buffer = io.BytesIO()
    img.save(buffer)
    return buffer.getvalue().decode("utf-8")


def _normalize_totp_code(code: str) -> str:
    if not isinstance(code, str):
        return ""
    return _CODE_CLEAN_RE.sub("", code.strip())


def verify_totp_code(
    secret: str,
    code: str,
    *,
    valid_window: int = 1,
    last_used_timestep: int | None = None,
    at_time: datetime | float | None = None,
) -> TOTPVerificationResult:
    """Verify a TOTP 6-digit code with window support and timestep replay protection."""
    if not secret:
        return TOTPVerificationResult(valid=False, reason="Missing TOTP secret.")
    normalized = _normalize_totp_code(code)
    if not normalized.isdigit() or len(normalized) != 6:
        return TOTPVerificationResult(valid=False, reason="TOTP code must be 6 digits.")
    if valid_window < 0 or valid_window > 5:
        raise ValueError("valid_window must be between 0 and 5.")

    if at_time is None:
        check_dt = datetime.now(UTC)
    elif isinstance(at_time, (int, float)):
        check_dt = datetime.fromtimestamp(float(at_time), tz=UTC)
    else:
        check_dt = at_time if at_time.tzinfo is not None else at_time.replace(tzinfo=UTC)

    totp = pyotp.TOTP(secret)
    center_step = totp.timecode(check_dt)
    for offset in range(-valid_window, valid_window + 1):
        candidate_step = center_step + offset
        if last_used_timestep is not None and candidate_step <= last_used_timestep:
            continue
        candidate_time = datetime.fromtimestamp(candidate_step * totp.interval, tz=UTC)
        if totp.verify(normalized, for_time=candidate_time, valid_window=0):
            return TOTPVerificationResult(valid=True, timestep=candidate_step)

    if last_used_timestep is not None and totp.verify(normalized, for_time=check_dt, valid_window=valid_window):
        return TOTPVerificationResult(valid=False, reason="TOTP code already used in this time window.")
    return TOTPVerificationResult(valid=False, reason="Invalid TOTP code.")


def generate_backup_codes(count: int = 8) -> list[str]:
    """Generate single-use human-readable backup recovery codes (XXXX-XXXX)."""
    if count < 1 or count > 32:
        raise ValueError("Backup code count must be between 1 and 32.")
    codes: list[str] = []
    for _ in range(count):
        left = "".join(secrets.choice(_BACKUP_ALPHABET) for _ in range(4))
        right = "".join(secrets.choice(_BACKUP_ALPHABET) for _ in range(4))
        codes.append(f"{left}-{right}")
    return codes


def _normalize_backup_code(code: str) -> str:
    if not isinstance(code, str):
        return ""
    return _CODE_CLEAN_RE.sub("", code.strip()).upper()


def hash_backup_codes(codes: Sequence[str]) -> list[str]:
    """Hash backup recovery codes with Argon2id before storage."""
    hashed: list[str] = []
    for code in codes:
        normalized = _normalize_backup_code(code)
        if len(normalized) < 6:
            raise ValueError("Backup code is too short to hash safely.")
        hashed.append(hash_password(normalized))
    return hashed


def verify_backup_code(
    code: str,
    hashed_codes: Sequence[str],
) -> BackupCodeVerificationResult:
    """Verify a backup code against stored hashes and return remaining single-use hashes."""
    normalized = _normalize_backup_code(code)
    hashes_list = list(hashed_codes)
    if not normalized or not hashes_list:
        return BackupCodeVerificationResult(valid=False, remaining_hashes=hashes_list)

    matched_idx: int | None = None
    for idx, stored_hash in enumerate(hashes_list):
        if verify_password(normalized, stored_hash) and matched_idx is None:
            matched_idx = idx

    if matched_idx is None:
        return BackupCodeVerificationResult(valid=False, remaining_hashes=hashes_list)

    remaining = [h for i, h in enumerate(hashes_list) if i != matched_idx]
    return BackupCodeVerificationResult(
        valid=True,
        matched_index=matched_idx,
        remaining_hashes=remaining,
    )
