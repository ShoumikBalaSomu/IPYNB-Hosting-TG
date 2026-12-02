"""Append-only SHA-256 hash-chained immutable audit log helper and verifier."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any

from pydantic import BaseModel, Field

GENESIS_HASH = "0" * 64


class AuditEvent(BaseModel):
    """Single immutable audit record linked to the preceding entry's hash."""

    seq: int
    timestamp: str
    actor: str
    actor_role: str | None = None
    action: str
    resource_type: str
    resource_id: str | None = None
    outcome: str = "success"
    ip_address: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    event_hash: str

    def hash_payload(self) -> dict[str, Any]:
        """Return the canonical dictionary covered by event_hash."""
        return {
            "seq": self.seq,
            "timestamp": self.timestamp,
            "actor": self.actor,
            "actor_role": self.actor_role,
            "action": self.action,
            "resource_type": self.resource_type,
            "resource_id": self.resource_id,
            "outcome": self.outcome,
            "ip_address": self.ip_address,
            "metadata": self.metadata,
        }


class AuditVerificationResult(BaseModel):
    """Result of verifying hash linkage across an audit log sequence."""

    valid: bool
    checked_count: int
    broken_seq: int | None = None
    reason: str | None = None


def canonical_event_json(payload: Mapping[str, Any]) -> str:
    """Serialize an audit payload deterministically for SHA-256 chaining."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def compute_event_hash(prev_hash: str, payload: Mapping[str, Any]) -> str:
    """Compute SHA-256(prev_hash + canonical_event_json(payload))."""
    material = (prev_hash + canonical_event_json(payload)).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


class AuditChain:
    """Thread-safe tamper-evident audit chain supporting memory, JSONL files, and DB persistence."""

    def __init__(
        self,
        log_path: str | Path | None = None,
        *,
        genesis_hash: str = GENESIS_HASH,
        fsync_on_write: bool = False,
    ) -> None:
        self.log_path = Path(log_path) if log_path is not None else None
        self.genesis_hash = genesis_hash
        self.fsync_on_write = fsync_on_write
        self._lock = threading.Lock()
        self._events: list[AuditEvent] = []

        if self.log_path is not None and self.log_path.exists():
            self._load_existing()

    def _load_existing(self) -> None:
        if self.log_path is None:
            return
        loaded: list[AuditEvent] = []
        with self.log_path.open("r", encoding="utf-8") as handle:
            for line_num, raw_line in enumerate(handle, start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    loaded.append(AuditEvent.model_validate_json(stripped))
                except Exception as exc:
                    raise ValueError(f"Corrupt audit log entry on line {line_num}: {exc}") from exc
        result = self.verify_chain(loaded, genesis_hash=self.genesis_hash)
        if not result.valid:
            raise ValueError(
                f"Existing audit log failed integrity check at seq={result.broken_seq}: {result.reason}"
            )
        self._events = loaded

    @staticmethod
    def create_entry(
        prev_hash: str,
        seq: int,
        *,
        actor: str,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
        outcome: str = "success",
        actor_role: str | None = None,
        ip_address: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> AuditEvent:
        """Create a single signed AuditEvent linked to prev_hash (stateless DB-friendly helper)."""
        ts = timestamp or datetime.now(UTC).isoformat()
        meta_dict = dict(metadata) if metadata else {}
        payload = {
            "seq": int(seq),
            "timestamp": ts,
            "actor": str(actor),
            "actor_role": actor_role,
            "action": str(action),
            "resource_type": str(resource_type),
            "resource_id": resource_id,
            "outcome": str(outcome),
            "ip_address": ip_address,
            "metadata": meta_dict,
        }
        event_hash = compute_event_hash(prev_hash, payload)
        return AuditEvent(
            **payload,
            prev_hash=prev_hash,
            event_hash=event_hash,
        )

    def last_hash(self) -> str:
        """Return the latest event hash, or genesis_hash when empty."""
        with self._lock:
            return self._events[-1].event_hash if self._events else self.genesis_hash

    def events(self) -> list[AuditEvent]:
        """Return a shallow copy of recorded audit events."""
        with self._lock:
            return list(self._events)

    def append(
        self,
        *,
        actor: str,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
        outcome: str = "success",
        actor_role: str | None = None,
        ip_address: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> AuditEvent:
        """Append a newly chained AuditEvent in memory and optionally to append-only JSONL."""
        with self._lock:
            prev_hash = self._events[-1].event_hash if self._events else self.genesis_hash
            next_seq = (self._events[-1].seq + 1) if self._events else 1
            entry = self.create_entry(
                prev_hash=prev_hash,
                seq=next_seq,
                actor=actor,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                outcome=outcome,
                actor_role=actor_role,
                ip_address=ip_address,
                metadata=metadata,
                timestamp=timestamp,
            )
            if self.log_path is not None:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as handle:
                    handle.write(entry.model_dump_json() + "\n")
                    handle.flush()
                    if self.fsync_on_write:
                        os.fsync(handle.fileno())
            self._events.append(entry)
            return entry

    def verify(self) -> AuditVerificationResult:
        """Verify integrity of all events held by this AuditChain."""
        with self._lock:
            snapshot = list(self._events)
        return self.verify_chain(snapshot, genesis_hash=self.genesis_hash)

    @staticmethod
    def verify_chain(
        events: Iterable[AuditEvent | Mapping[str, Any]],
        *,
        genesis_hash: str = GENESIS_HASH,
    ) -> AuditVerificationResult:
        """Verify prev_hash linkage, sequence continuity, and SHA-256 digests across events."""
        expected_prev = genesis_hash
        expected_seq: int | None = None
        checked = 0

        for raw_item in events:
            event = raw_item if isinstance(raw_item, AuditEvent) else AuditEvent.model_validate(raw_item)
            checked += 1
            if expected_seq is None:
                if event.seq not in (0, 1):
                    return AuditVerificationResult(
                        valid=False,
                        checked_count=checked,
                        broken_seq=event.seq,
                        reason=f"Chain must start at seq 0 or 1, got {event.seq}.",
                    )
                expected_seq = event.seq
            elif event.seq != expected_seq:
                return AuditVerificationResult(
                    valid=False,
                    checked_count=checked,
                    broken_seq=event.seq,
                    reason=f"Sequence gap or reorder: expected {expected_seq}, got {event.seq}.",
                )

            if event.prev_hash != expected_prev:
                return AuditVerificationResult(
                    valid=False,
                    checked_count=checked,
                    broken_seq=event.seq,
                    reason=f"prev_hash mismatch at seq {event.seq}.",
                )

            recomputed = compute_event_hash(event.prev_hash, event.hash_payload())
            if recomputed != event.event_hash:
                return AuditVerificationResult(
                    valid=False,
                    checked_count=checked,
                    broken_seq=event.seq,
                    reason=f"event_hash tampering detected at seq {event.seq}.",
                )

            expected_prev = event.event_hash
            expected_seq += 1

        return AuditVerificationResult(valid=True, checked_count=checked)
