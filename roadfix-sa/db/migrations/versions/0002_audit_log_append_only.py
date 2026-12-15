"""Audit_Log append-only and 5-year retention guards.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12

The baseline created the hash-chained ``audit_log`` table. This revision adds the database
guards that back the Audit_Log library (``roadfix_common.audit``):

* ``action_type`` is limited to the values of ``AuditActionType`` (Requirement 16.1).
* ``UPDATE`` of any entry is refused (Requirement 16.7), with SQLSTATE ``RFA01``.
* ``DELETE`` is refused (``RFA01``) unless the transaction has set
  ``roadfix.audit_retention_purge = 'on'``, which only the library's retention purge does; even
  then an entry younger than 5 years by the database clock is refused with SQLSTATE ``RFA02``
  (Requirement 16.4).
* ``TRUNCATE`` is always refused (``RFA01``).

Every refusal carries ``DETAIL`` ``audit_log_id=<id>;operation=<UPDATE|DELETE|TRUNCATE>`` so the
library can record the rejected attempt as a new entry (Requirement 16.7). A trigger cannot do
that itself: raising the error rolls back anything it writes. The purge flag is a guard against
accidental deletion, not an access control; production database roles of the services hold no
``UPDATE``, ``DELETE`` or ``TRUNCATE`` grant on ``audit_log``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from roadfix_common.domain.enums import AuditActionType

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

IMMUTABLE_SQLSTATE = "RFA01"
RETENTION_SQLSTATE = "RFA02"
RETENTION_INTERVAL = "5 years"
PURGE_SETTING = "roadfix.audit_retention_purge"


def _action_type_check() -> str:
    values = ", ".join("'" + a.value.replace("'", "''") + "'" for a in AuditActionType)
    return f"action_type IN ({values})"


_ROW_GUARD = f"""
CREATE FUNCTION audit_log_guard_row() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'Audit_Log entry % cannot be changed: the Audit_Log is append-only', OLD.id
            USING ERRCODE = '{IMMUTABLE_SQLSTATE}',
                  DETAIL = format('audit_log_id=%s;operation=UPDATE', OLD.id);
    END IF;
    IF coalesce(current_setting('{PURGE_SETTING}', true), '') <> 'on' THEN
        RAISE EXCEPTION 'Audit_Log entry % cannot be deleted: the Audit_Log is append-only', OLD.id
            USING ERRCODE = '{IMMUTABLE_SQLSTATE}',
                  DETAIL = format('audit_log_id=%s;operation=DELETE', OLD.id);
    END IF;
    IF OLD.occurred_at >= now() - interval '{RETENTION_INTERVAL}' THEN
        RAISE EXCEPTION 'Audit_Log entry % is younger than {RETENTION_INTERVAL} and cannot be removed', OLD.id
            USING ERRCODE = '{RETENTION_SQLSTATE}',
                  DETAIL = format('audit_log_id=%s;operation=DELETE', OLD.id);
    END IF;
    RETURN OLD;
END
$$
"""

_TRUNCATE_GUARD = f"""
CREATE FUNCTION audit_log_guard_truncate() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'The Audit_Log cannot be truncated: the Audit_Log is append-only'
        USING ERRCODE = '{IMMUTABLE_SQLSTATE}',
              DETAIL = 'audit_log_id=*;operation=TRUNCATE';
END
$$
"""


def upgrade() -> None:
    op.create_check_constraint("action_type", "audit_log", _action_type_check())
    op.execute(_ROW_GUARD)
    op.execute(_TRUNCATE_GUARD)
    op.execute(
        "CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log"
        " FOR EACH ROW EXECUTE FUNCTION audit_log_guard_row()"
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log"
        " FOR EACH STATEMENT EXECUTE FUNCTION audit_log_guard_truncate()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log")
    op.execute("DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log")
    op.execute("DROP FUNCTION IF EXISTS audit_log_guard_truncate()")
    op.execute("DROP FUNCTION IF EXISTS audit_log_guard_row()")
    op.drop_constraint(op.f("ck_audit_log_action_type"), "audit_log", type_="check")

