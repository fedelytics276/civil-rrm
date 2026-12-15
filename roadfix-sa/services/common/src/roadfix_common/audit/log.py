"""The append-only, hash-chained Audit_Log (Requirement 16).

:class:`AuditLog` appends entries inside the caller's transaction, so an entry commits or
rolls back together with the domain change it describes (Requirement 16.1). Appends are
serialised with a transaction-scoped advisory lock: the chain tail is read and the new entry
inserted while the lock is held, so ``id`` order is chain order and two writers never chain to
the same entry (the baseline's unique ``prev_hash`` is the backstop). Run appends at the
default READ COMMITTED isolation level; under REPEATABLE READ a stale tail makes the insert
fail on that unique constraint rather than fork the chain.

:func:`check_integrity` re-computes the chain (Requirement 16.3). :meth:`AuditLog.purge_expired`
removes entries older than 5 years from the start of the chain (Requirement 16.4) and appends a
purge entry that records the hash of the last removed entry, which becomes the chain's new
starting point.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from roadfix_common.audit.canonical import (
    GENESIS_HASH,
    canonical_entry,
    canonical_json,
    chain_hash,
    normalise,
    parse_stored_json,
)
from roadfix_common.audit.errors import AuditMutationViolation, AuditWriteError
from roadfix_common.clock import Clock, SystemClock, to_sast
from roadfix_common.domain.enums import AuditActionType

Bind = Session | Connection

AUDIT_LOG_RECORD_TYPE = "audit_log"
"""``record_type`` of entries about the Audit_Log itself (purges, rejected mutation attempts)."""
RETENTION_YEARS = 5
PURGE_SETTING = "roadfix.audit_retention_purge"
ADVISORY_LOCK_KEY = int.from_bytes(b"RFAUDLOG", "big", signed=True)

_LIMITS = {"actor": 255, "record_type": 100, "record_id": 255}
_ANCHOR_HASH_KEY = "last_removed_entry_hash"


@dataclass(frozen=True)
class AuditRecord:
    """An Audit_Log entry to append (Requirement 16.1).

    ``previous_value`` is empty (``None``) for a create and ``new_value`` is empty for a
    delete. Values may be any JSON-like structure, Pydantic models, enums, UUIDs, dates and
    timezone-aware datetimes; see :mod:`roadfix_common.audit.canonical`.
    """

    actor: str
    """User account identifier, or the name of the Platform component."""
    action_type: AuditActionType
    record_type: str
    record_id: str
    previous_value: Any = None
    new_value: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "action_type", AuditActionType(self.action_type))
        for field, limit in _LIMITS.items():
            value = getattr(self, field)
            if not isinstance(value, str) or not 1 <= len(value) <= limit:
                raise ValueError(f"{field} must be a string of 1 to {limit} characters")
        if self.action_type is AuditActionType.CREATE and self.previous_value is not None:
            raise ValueError("a create entry has no previous value")
        if self.action_type is AuditActionType.DELETE and self.new_value is not None:
            raise ValueError("a delete entry has no new value")


@dataclass(frozen=True)
class AuditEntry:
    """A stored Audit_Log entry."""

    id: int
    occurred_at: datetime
    actor: str
    action_type: AuditActionType
    record_type: str
    record_id: str
    previous_value: Any
    new_value: Any
    prev_hash: bytes
    entry_hash: bytes


class IntegrityReport(BaseModel):
    """Result of the Audit_Log integrity check (Requirement 16.3)."""

    model_config = ConfigDict(frozen=True)

    intact: bool
    entries_checked: int
    first_broken_entry_id: int | None = None
    first_broken_entry_timestamp: datetime | None = None


@dataclass(frozen=True)
class PurgeResult:
    entries_removed: int
    first_removed_entry_id: int | None = None
    last_removed_entry_id: int | None = None
    purge_entry: AuditEntry | None = None


def years_before(moment: datetime, years: int) -> datetime:
    """Same calendar date ``years`` earlier; 29 February maps to 28 February, as in PostgreSQL."""
    try:
        return moment.replace(year=moment.year - years)
    except ValueError:
        return moment.replace(year=moment.year - years, day=28)


def _json_param(value: Any) -> str | None:
    return None if value is None else canonical_json(value)


class AuditLog:
    """Appends, purges and records rejected attempts, timestamping entries with ``clock``."""

    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or SystemClock()

    def append(self, bind: Bind, record: AuditRecord) -> AuditEntry:
        """Append ``record`` in the caller's transaction and return the stored entry.

        Raises :class:`AuditWriteError` if the entry cannot be written; the caller's
        transaction must then be rolled back and the action rejected (Requirement 16.6).
        """
        previous_value = normalise(record.previous_value)
        new_value = normalise(record.new_value)
        occurred_at = self.clock.now_to_second()
        try:
            _lock(bind)
            prev_hash = _tail_hash(bind)
            entry_hash = chain_hash(
                prev_hash,
                canonical_entry(
                    occurred_at=occurred_at,
                    actor=record.actor,
                    action_type=record.action_type,
                    record_type=record.record_type,
                    record_id=record.record_id,
                    previous_value=previous_value,
                    new_value=new_value,
                ),
            )
            entry_id = bind.execute(
                text(
                    "INSERT INTO audit_log (occurred_at, actor, action_type, record_type, record_id,"
                    " previous_value, new_value, prev_hash, entry_hash)"
                    " VALUES (:occurred_at, :actor, :action_type, :record_type, :record_id,"
                    " CAST(:previous_value AS jsonb), CAST(:new_value AS jsonb), :prev_hash, :entry_hash)"
                    " RETURNING id"
                ),
                {
                    "occurred_at": occurred_at,
                    "actor": record.actor,
                    "action_type": record.action_type.value,
                    "record_type": record.record_type,
                    "record_id": record.record_id,
                    "previous_value": _json_param(previous_value),
                    "new_value": _json_param(new_value),
                    "prev_hash": prev_hash,
                    "entry_hash": entry_hash,
                },
            ).scalar_one()
        except SQLAlchemyError as exc:
            raise AuditWriteError() from exc
        return AuditEntry(
            id=entry_id,
            occurred_at=occurred_at,
            actor=record.actor,
            action_type=record.action_type,
            record_type=record.record_type,
            record_id=record.record_id,
            previous_value=previous_value,
            new_value=new_value,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )

    def record_rejected_attempt(self, bind: Bind, *, actor: str, violation: AuditMutationViolation) -> AuditEntry:
        """Record a refused change or deletion of an Audit_Log entry as a new entry (16.7)."""
        return self.append(
            bind,
            AuditRecord(
                actor=actor,
                action_type=AuditActionType.REJECTED_ATTEMPT,
                record_type=AUDIT_LOG_RECORD_TYPE,
                record_id=violation.entry_id,
                new_value={
                    "attempted_action": violation.attempted_action,
                    "operation": violation.operation,
                    "reason": violation.message,
                },
            ),
        )

    def purge_expired(self, bind: Bind, *, actor: str) -> PurgeResult:
        """Remove entries older than 5 years from the start of the chain (Requirement 16.4).

        Only a prefix of the chain is removed, stopping at the first entry younger than 5
        years, and the newest entry is always kept so the chain has a tail. The database
        guard independently refuses any entry younger than 5 years by its own clock. A purge
        entry records the removed range and the hash of the last removed entry.
        """
        cutoff = years_before(self.clock.now(), RETENTION_YEARS)
        _lock(bind)
        bounds = bind.execute(
            text(
                "SELECT min(id) AS first_id, max(id) AS last_id,"
                " min(id) FILTER (WHERE occurred_at >= :cutoff) AS first_kept_id FROM audit_log"
            ),
            {"cutoff": cutoff},
        ).one()
        if bounds.last_id is None:
            return PurgeResult(entries_removed=0)
        keep_from = min(bounds.last_id, bounds.first_kept_id or bounds.last_id)
        last_removed = bind.execute(
            text("SELECT id, entry_hash FROM audit_log WHERE id < :keep ORDER BY id DESC LIMIT 1"),
            {"keep": keep_from},
        ).one_or_none()
        if last_removed is None:
            return PurgeResult(entries_removed=0)
        bind.execute(text("SELECT set_config(:name, 'on', true)"), {"name": PURGE_SETTING})
        removed = bind.execute(
            text("DELETE FROM audit_log WHERE id <= :last"), {"last": last_removed.id}
        ).rowcount
        bind.execute(text("SELECT set_config(:name, 'off', true)"), {"name": PURGE_SETTING})
        purge_entry = self.append(
            bind,
            AuditRecord(
                actor=actor,
                action_type=AuditActionType.DELETE,
                record_type=AUDIT_LOG_RECORD_TYPE,
                record_id=f"{bounds.first_id}-{last_removed.id}",
                previous_value={
                    "first_removed_entry_id": bounds.first_id,
                    "last_removed_entry_id": last_removed.id,
                    _ANCHOR_HASH_KEY: bytes(last_removed.entry_hash).hex(),
                    "entries_removed": removed,
                },
            ),
        )
        return PurgeResult(
            entries_removed=removed,
            first_removed_entry_id=bounds.first_id,
            last_removed_entry_id=last_removed.id,
            purge_entry=purge_entry,
        )


def _lock(bind: Bind) -> None:
    bind.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADVISORY_LOCK_KEY})


def _tail_hash(bind: Bind) -> bytes:
    tail = bind.execute(text("SELECT entry_hash FROM audit_log ORDER BY id DESC LIMIT 1")).scalar_one_or_none()
    return GENESIS_HASH if tail is None else bytes(tail)


def _chain_start(bind: Bind) -> bytes:
    """Expected ``prev_hash`` of the first stored entry: genesis, or the latest purge anchor."""
    anchor = bind.execute(
        text(
            "SELECT previous_value ->> :key FROM audit_log"
            " WHERE record_type = :record_type AND action_type = :action AND previous_value ? :key"
            " ORDER BY id DESC LIMIT 1"
        ),
        {"key": _ANCHOR_HASH_KEY, "record_type": AUDIT_LOG_RECORD_TYPE, "action": AuditActionType.DELETE.value},
    ).scalar_one_or_none()
    if anchor is None:
        return GENESIS_HASH
    try:
        return bytes.fromhex(anchor)
    except ValueError:
        return b""  # an unreadable anchor cannot match any entry, so the check reports a break


def check_integrity(bind: Bind, *, batch_size: int = 1000) -> IntegrityReport:
    """Re-compute the hash chain and report whether it is intact (Requirement 16.3).

    Detects an altered entry (its hash no longer matches its content), a removed entry (the
    next entry's ``prev_hash`` no longer matches) and an inserted entry (its ``prev_hash`` or
    the next entry's does not match). Run it in one REPEATABLE READ transaction for a
    consistent snapshot.
    """
    expected_prev = _chain_start(bind)
    checked = 0
    broken: tuple[int, datetime] | None = None
    rows = bind.execute(
        text(
            "SELECT id, occurred_at, actor, action_type, record_type, record_id,"
            " previous_value::text AS previous_value, new_value::text AS new_value, prev_hash, entry_hash"
            " FROM audit_log ORDER BY id"
        ),
        execution_options={"yield_per": batch_size},
    )
    for row in rows:
        checked += 1
        if broken is not None:
            continue
        stored_hash = bytes(row.entry_hash)
        recomputed = chain_hash(
            bytes(row.prev_hash),
            canonical_entry(
                occurred_at=row.occurred_at,
                actor=row.actor,
                action_type=row.action_type,
                record_type=row.record_type,
                record_id=row.record_id,
                previous_value=parse_stored_json(row.previous_value),
                new_value=parse_stored_json(row.new_value),
            ),
        )
        if bytes(row.prev_hash) != expected_prev or recomputed != stored_hash:
            broken = (row.id, to_sast(row.occurred_at))
        expected_prev = stored_hash
    if broken is None:
        return IntegrityReport(intact=True, entries_checked=checked)
    return IntegrityReport(
        intact=False,
        entries_checked=checked,
        first_broken_entry_id=broken[0],
        first_broken_entry_timestamp=broken[1],
    )
