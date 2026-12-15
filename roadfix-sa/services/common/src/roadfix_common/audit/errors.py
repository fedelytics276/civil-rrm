"""Audit_Log errors and recognition of the database guard's refusals."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.exc import DBAPIError

from roadfix_common.domain.enums import AuditActionType

IMMUTABLE_SQLSTATE = "RFA01"
"""Raised by the database for any UPDATE, DELETE or TRUNCATE of the Audit_Log (Requirement 16.7)."""
RETENTION_SQLSTATE = "RFA02"
"""Raised by the database for removal of an entry younger than 5 years (Requirement 16.4)."""

ACTION_NOT_SAVED_MESSAGE = "The action was not saved because its Audit_Log entry could not be recorded."


class AuditError(Exception):
    """Base class for Audit_Log errors."""


class AuditWriteError(AuditError):
    """The Audit_Log entry could not be recorded, so the action was rejected (Requirement 16.6).

    ``str(error)`` is the message to show the actor.
    """

    def __init__(self, message: str = ACTION_NOT_SAVED_MESSAGE) -> None:
        super().__init__(message)


class MissingAuditEntryError(AuditWriteError):
    """An audited transaction tried to commit without recording any Audit_Log entry."""


@dataclass(frozen=True)
class AuditMutationViolation:
    """A refusal by the database guard on ``audit_log``."""

    entry_id: str
    """Id of the targeted entry, or ``"*"`` for a TRUNCATE."""
    operation: str
    """``UPDATE``, ``DELETE`` or ``TRUNCATE``."""
    retention: bool
    """True when the refusal was for an entry younger than 5 years."""
    message: str

    @property
    def attempted_action(self) -> AuditActionType:
        return AuditActionType.CHANGE if self.operation == "UPDATE" else AuditActionType.DELETE


class AuditLogImmutableError(AuditError):
    """An attempt to change or delete an Audit_Log entry was rejected and recorded (Requirement 16.7)."""

    def __init__(self, violation: AuditMutationViolation) -> None:
        super().__init__(violation.message)
        self.violation = violation


def audit_mutation_violation(error: BaseException) -> AuditMutationViolation | None:
    """The guard refusal carried by ``error``, or ``None`` if it is some other error."""
    orig = error.orig if isinstance(error, DBAPIError) else error
    sqlstate = getattr(orig, "sqlstate", None)
    if sqlstate not in (IMMUTABLE_SQLSTATE, RETENTION_SQLSTATE):
        return None
    diag = getattr(orig, "diag", None)
    detail = getattr(diag, "message_detail", None) or ""
    message = getattr(diag, "message_primary", None) or str(orig)
    fields = dict(part.split("=", 1) for part in detail.split(";") if "=" in part)
    return AuditMutationViolation(
        entry_id=fields.get("audit_log_id", "*"),
        operation=fields.get("operation", "UPDATE"),
        retention=sqlstate == RETENTION_SQLSTATE,
        message=message,
    )
