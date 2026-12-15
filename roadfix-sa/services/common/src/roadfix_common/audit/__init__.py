"""Hash-chained, append-only Audit_Log library (Requirement 16).

* :class:`AuditLog` appends entries, records rejected mutation attempts and purges entries
  older than 5 years.
* :func:`audited_transaction` is the write-before-confirm helper: a domain change commits only
  together with its Audit_Log entry.
* :func:`check_integrity` re-computes the chain; :func:`create_audit_router` exposes it as
  ``GET /audit/integrity``.

The database side (append-only and retention triggers) is Alembic revision ``0002`` in
``db/migrations``.
"""

from roadfix_common.audit.api import create_audit_router
from roadfix_common.audit.canonical import GENESIS_HASH, canonical_entry, canonical_json, chain_hash
from roadfix_common.audit.errors import (
    ACTION_NOT_SAVED_MESSAGE,
    IMMUTABLE_SQLSTATE,
    RETENTION_SQLSTATE,
    AuditError,
    AuditLogImmutableError,
    AuditMutationViolation,
    AuditWriteError,
    MissingAuditEntryError,
    audit_mutation_violation,
)
from roadfix_common.audit.log import (
    AUDIT_LOG_RECORD_TYPE,
    RETENTION_YEARS,
    AuditEntry,
    AuditLog,
    AuditRecord,
    IntegrityReport,
    PurgeResult,
    check_integrity,
)
from roadfix_common.audit.transaction import AuditedTransaction, audited_transaction, guard_audit_log
from roadfix_common.domain.enums import AuditActionType

__all__ = [
    "ACTION_NOT_SAVED_MESSAGE",
    "AUDIT_LOG_RECORD_TYPE",
    "GENESIS_HASH",
    "IMMUTABLE_SQLSTATE",
    "RETENTION_SQLSTATE",
    "RETENTION_YEARS",
    "AuditActionType",
    "AuditEntry",
    "AuditError",
    "AuditLog",
    "AuditLogImmutableError",
    "AuditMutationViolation",
    "AuditRecord",
    "AuditWriteError",
    "AuditedTransaction",
    "IntegrityReport",
    "MissingAuditEntryError",
    "PurgeResult",
    "audit_mutation_violation",
    "audited_transaction",
    "canonical_entry",
    "canonical_json",
    "chain_hash",
    "check_integrity",
    "create_audit_router",
    "guard_audit_log",
]
