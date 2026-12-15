"""Write-before-confirm transactions and recording of refused Audit_Log mutations.

:func:`audited_transaction` runs a domain change and its Audit_Log entries in one database
transaction (Requirements 16.1, 16.6)::

    with audited_transaction(session_factory, audit) as tx:
        incident.status = IncidentStatus.VERIFIED
        tx.record(AuditRecord(actor=user_id, action_type=AuditActionType.CHANGE,
                              record_type="incident", record_id=str(incident.id),
                              previous_value={"status": "received"},
                              new_value={"status": "verified"}))
    # Only now may the service confirm the action to the actor.

If the entry cannot be written, or no entry was recorded, the whole transaction is rolled back
and :class:`AuditWriteError` is raised, whose message tells the actor the action was not saved.

:func:`guard_audit_log` wraps work that could touch ``audit_log`` (for example administrative
tooling). When the database guard refuses a change or deletion of an entry, the refusal is
recorded as a new entry in a separate transaction and :class:`AuditLogImmutableError` is raised
(Requirement 16.7).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit.errors import (
    AuditLogImmutableError,
    MissingAuditEntryError,
    audit_mutation_violation,
)
from roadfix_common.audit.log import AuditEntry, AuditLog, AuditRecord


class AuditedTransaction:
    """Handle yielded by :func:`audited_transaction`."""

    def __init__(self, session: Session, audit: AuditLog) -> None:
        self.session = session
        self._audit = audit
        self._entries: list[AuditEntry] = []

    @property
    def entries(self) -> tuple[AuditEntry, ...]:
        return tuple(self._entries)

    def record(self, record: AuditRecord) -> AuditEntry:
        """Write ``record`` to the Audit_Log in this transaction.

        Pending domain changes are flushed first, so a failing domain change raises its own
        error rather than being reported as an Audit_Log failure.
        """
        self.session.flush()
        entry = self._audit.append(self.session, record)
        self._entries.append(entry)
        return entry


@contextmanager
def audited_transaction(factory: sessionmaker[Session], audit: AuditLog) -> Iterator[AuditedTransaction]:
    """One transaction holding a domain change and the Audit_Log entries that describe it.

    Commits on normal exit only if at least one entry was recorded. Any error, including
    :class:`AuditWriteError`, rolls back the domain change and the entries together.
    """
    with factory() as session, session.begin():
        tx = AuditedTransaction(session, audit)
        yield tx
        if not tx.entries:
            raise MissingAuditEntryError()
        session.flush()


@contextmanager
def guard_audit_log(factory: sessionmaker[Session], audit: AuditLog, *, actor: str) -> Iterator[Session]:
    """A transaction in which refused Audit_Log mutations are recorded as new entries.

    The refused transaction is rolled back; the rejected attempt, with ``actor`` and a
    timestamp, is then appended in a new transaction and :class:`AuditLogImmutableError` raised.
    """
    try:
        with factory() as session, session.begin():
            yield session
    except DBAPIError as exc:
        violation = audit_mutation_violation(exc)
        if violation is None:
            raise
        with factory() as session, session.begin():
            audit.record_rejected_attempt(session, actor=actor, violation=violation)
        raise AuditLogImmutableError(violation) from exc
