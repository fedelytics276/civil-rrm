"""MFA failure counting and the 15-minute sign-in block (Requirement 17.8).

Sign-in outcomes are kept in the Audit_Log, so the count of consecutive failures is shared by
every service instance and tamper-evident, and the block is recorded as the requirement asks:

* a failed MFA attempt is a ``rejected attempt`` entry (``record_type="sign_in"``,
  ``outcome="mfa_failed"``);
* a successful sign-in is a ``create`` entry (``record_type="sign_in"``, ``outcome="success"``)
  and ends a run of failures;
* the 5th consecutive failure appends a ``create`` entry with ``record_type="account_lockout"``
  that blocks the account for 15 minutes from its timestamp;
* an attempt while blocked is a ``rejected attempt`` (``outcome="account_locked"``) and does
  not extend the block.

The count restarts after a block. Appending takes the Audit_Log's transaction-scoped lock, so
failures are counted after the append, while the lock is held, and concurrent attempts for one
account are counted exactly once.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord
from roadfix_common.clock import Clock, to_sast

MAX_CONSECUTIVE_MFA_FAILURES = 5
LOCKOUT_DURATION = timedelta(minutes=15)
SIGN_IN_RECORD_TYPE = "sign_in"
LOCKOUT_RECORD_TYPE = "account_lockout"


class SignInOutcome(StrEnum):
    SUCCESS = "success"
    MFA_FAILED = "mfa_failed"
    ACCOUNT_LOCKED = "account_locked"


@dataclass(frozen=True)
class SignInResult:
    allowed: bool
    outcome: SignInOutcome
    consecutive_failures: int = 0
    locked_until: datetime | None = None


class SignInGuard:
    """Records sign-in outcomes and answers whether an account is blocked."""

    def __init__(self, factory: sessionmaker[Session], audit: AuditLog) -> None:
        self._factory = factory
        self._audit = audit

    @property
    def clock(self) -> Clock:
        """The Audit_Log's clock, which timestamps the block."""
        return self._audit.clock

    def locked_until(self, subject: str, *, session: Session | None = None) -> datetime | None:
        """End of the block in force for ``subject``, or ``None`` if it may sign in."""
        if session is not None:
            return self._locked_until(session, subject)
        with self._factory() as own:
            return self._locked_until(own, subject)

    def record_failure(self, subject: str) -> SignInResult:
        """Record a failed MFA attempt; block the account on the 5th in a row."""
        with self._factory() as session, session.begin():
            until = self._locked_until(session, subject)
            if until is not None:
                return self._record_blocked(session, subject, until)
            self._append(session, subject, AuditActionType.REJECTED_ATTEMPT, SignInOutcome.MFA_FAILED)
            failures = self._consecutive_failures(session, subject)
            if failures < MAX_CONSECUTIVE_MFA_FAILURES:
                return SignInResult(False, SignInOutcome.MFA_FAILED, consecutive_failures=failures)
            locked_from = self.clock.now_to_second()
            until = locked_from + LOCKOUT_DURATION
            self._audit.append(
                session,
                AuditRecord(
                    actor=subject,
                    action_type=AuditActionType.CREATE,
                    record_type=LOCKOUT_RECORD_TYPE,
                    record_id=subject,
                    new_value={
                        "reason": f"{failures} consecutive failed multi-factor attempts",
                        "consecutive_failures": failures,
                        "locked_from": locked_from,
                        "locked_until": until,
                    },
                ),
            )
            return SignInResult(False, SignInOutcome.ACCOUNT_LOCKED, consecutive_failures=failures, locked_until=until)

    def record_success(self, subject: str) -> SignInResult:
        """Record a successful MFA sign-in, unless the account is blocked."""
        with self._factory() as session, session.begin():
            until = self._locked_until(session, subject)
            if until is not None:
                return self._record_blocked(session, subject, until)
            self._append(session, subject, AuditActionType.CREATE, SignInOutcome.SUCCESS)
            return SignInResult(True, SignInOutcome.SUCCESS)

    def _record_blocked(self, session: Session, subject: str, until: datetime) -> SignInResult:
        self._append(session, subject, AuditActionType.REJECTED_ATTEMPT, SignInOutcome.ACCOUNT_LOCKED)
        return SignInResult(False, SignInOutcome.ACCOUNT_LOCKED, locked_until=until)

    def _append(self, session: Session, subject: str, action: AuditActionType, outcome: SignInOutcome) -> None:
        self._audit.append(
            session,
            AuditRecord(
                actor=subject,
                action_type=action,
                record_type=SIGN_IN_RECORD_TYPE,
                record_id=subject,
                new_value={"outcome": outcome.value},
            ),
        )

    def _locked_until(self, session: Session, subject: str) -> datetime | None:
        locked_from = session.execute(
            text(
                "SELECT occurred_at FROM audit_log WHERE record_type = :record_type AND record_id = :subject"
                " ORDER BY id DESC LIMIT 1"
            ),
            {"record_type": LOCKOUT_RECORD_TYPE, "subject": subject},
        ).scalar_one_or_none()
        if locked_from is None:
            return None
        until = to_sast(locked_from) + LOCKOUT_DURATION
        return until if self.clock.now() < until else None

    def _consecutive_failures(self, session: Session, subject: str) -> int:
        """Failures since the last success or block, newest first, capped at the limit."""
        rows = session.execute(
            text(
                "SELECT record_type, new_value ->> 'outcome' AS outcome FROM audit_log"
                " WHERE record_type IN (:sign_in, :lockout) AND record_id = :subject"
                " ORDER BY id DESC LIMIT :limit"
            ),
            {
                "sign_in": SIGN_IN_RECORD_TYPE,
                "lockout": LOCKOUT_RECORD_TYPE,
                "subject": subject,
                "limit": MAX_CONSECUTIVE_MFA_FAILURES,
            },
        ).all()
        failures = 0
        for row in rows:
            if row.record_type != SIGN_IN_RECORD_TYPE or row.outcome != SignInOutcome.MFA_FAILED:
                break
            failures += 1
        return failures
