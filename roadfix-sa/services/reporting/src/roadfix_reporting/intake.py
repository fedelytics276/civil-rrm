"""Durable Report intake queue and the hand-off to the Dedup_Service (Requirements 19.3, 19.4, 19.5).

Receipt is confirmed only after the Report, its photos' metadata, its Audit_Log entry and its
``report_intake`` row have committed together (:meth:`IntakeQueue.enqueue` runs inside the
Reporting_Service's transaction). From then on the Report cannot be lost: the row stays pending
until a hand-off commits.

**Tiers.** Each Report takes the next position in its SAST calendar day
(``report_intake_day``). The position decides the hand-off deadline:

==== ======================== ==========================================================
Tier Reports of the day       Hand-off deadline after receipt
==== ======================== ==========================================================
1    1 to 50,000              :data:`TIER_1_HANDOFF` (5 minutes; Platform target, 19.3 sets none)
2    50,001 to 250,000        60 minutes (19.4)
3    more than 250,000        24 hours (19.5)
==== ======================== ==========================================================

**Hand-off.** :class:`IntakeDispatcher` takes pending Reports earliest deadline first
(``FOR UPDATE SKIP LOCKED``, so several workers can run) and calls the pluggable
:data:`HandoffHandler` once per Report, inside the transaction that marks the Report handed off.
A handler that writes to the database (the Dedup_Service) therefore commits its work and the
hand-off atomically. If the handler raises, its work is rolled back to a savepoint, the attempt
and error are recorded, and the Report is retried after a back-off. Delivery is at least once,
so handlers must be idempotent for a Report (Dedup idempotence, Requirement 5.3).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.clock import Clock, SystemClock, to_sast
from roadfix_common.domain import ReportChannel

logger = logging.getLogger(__name__)

TIER_1_HANDOFF = timedelta(minutes=5)
TIER_2_HANDOFF = timedelta(minutes=60)
TIER_3_HANDOFF = timedelta(hours=24)
_MAX_ERROR_LENGTH = 2000


@dataclass(frozen=True, slots=True)
class HandoffTier:
    number: int
    max_daily_position: int | None
    """Last position in the day this tier covers; ``None`` for no limit."""
    deadline: timedelta


DEFAULT_TIERS: tuple[HandoffTier, ...] = (
    HandoffTier(1, 50_000, TIER_1_HANDOFF),
    HandoffTier(2, 250_000, TIER_2_HANDOFF),
    HandoffTier(3, None, TIER_3_HANDOFF),
)


def tier_for(position: int, tiers: Sequence[HandoffTier] = DEFAULT_TIERS) -> HandoffTier:
    """The tier of the Report at ``position`` (1-based) in its SAST calendar day."""
    if position < 1:
        raise ValueError("a day's first Report has position 1")
    for tier in tiers:
        if tier.max_daily_position is None or position <= tier.max_daily_position:
            return tier
    raise ValueError("the last tier must have no daily limit")


@dataclass(frozen=True, slots=True)
class IntakeEntry:
    """The queue row written with a new Report."""

    received_day: date
    day_sequence: int
    tier: int
    handoff_deadline: datetime


class IntakeQueue:
    """Writes queue rows inside the Reporting_Service's transaction."""

    def __init__(self, tiers: Sequence[HandoffTier] = DEFAULT_TIERS) -> None:
        if not tiers or tiers[-1].max_daily_position is not None:
            raise ValueError("the last tier must have no daily limit")
        self.tiers = tuple(tiers)

    def enqueue(self, session: Session, report_id: UUID, received_at: datetime) -> IntakeEntry:
        received_at = to_sast(received_at)
        day = received_at.date()
        position = session.execute(
            text(
                "INSERT INTO report_intake_day (received_day, received_count) VALUES (:day, 1)"
                " ON CONFLICT (received_day) DO UPDATE"
                " SET received_count = report_intake_day.received_count + 1"
                " RETURNING received_count"
            ),
            {"day": day},
        ).scalar_one()
        tier = tier_for(position, self.tiers)
        deadline = received_at + tier.deadline
        session.execute(
            text(
                "INSERT INTO report_intake (report_id, received_day, day_sequence, tier, received_at,"
                " handoff_deadline, next_attempt_at)"
                " VALUES (:report_id, :day, :position, :tier, :received_at, :deadline, :received_at)"
            ),
            {
                "report_id": report_id,
                "day": day,
                "position": position,
                "tier": tier.number,
                "received_at": received_at,
                "deadline": deadline,
            },
        )
        return IntakeEntry(received_day=day, day_sequence=position, tier=tier.number, handoff_deadline=deadline)


# --- Hand-off -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntakeReport:
    """What the Dedup_Service receives for each Report."""

    report_id: UUID
    reference_number: str
    channel: ReportChannel
    longitude: float
    latitude: float
    description: str | None
    reporter_user_id: UUID | None
    reporter_subject: str | None
    submitted_at: datetime
    received_at: datetime
    tier: int
    handoff_deadline: datetime
    attempt: int
    """1 for the first hand-off attempt."""


@dataclass
class Handoff:
    """One hand-off: the Report, and the transaction that will mark it handed off."""

    session: Session
    report: IntakeReport
    _after_commit: list[Callable[[], None]] = field(default_factory=list)

    def after_commit(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` once the hand-off has committed (for example to enqueue the
        geographic assignment of a new Incident). Failures are logged, not raised."""
        self._after_commit.append(callback)


HandoffHandler = Callable[[Handoff], None]
"""The Dedup_Service entry point. Raise to refuse the hand-off; it is then retried."""


@dataclass(frozen=True, slots=True)
class DispatchResult:
    handed_off: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class IntakeBacklog:
    pending: int
    overdue: int
    next_deadline: datetime | None


_CLAIM = text(
    "SELECT i.report_id, i.tier, i.handoff_deadline, i.attempts, r.reference_number, r.channel,"
    " ST_X(r.location) AS longitude, ST_Y(r.location) AS latitude, r.description, r.reporter_user_id,"
    " r.reporter_subject, r.submitted_at, r.received_at"
    " FROM report_intake i JOIN report r ON r.id = i.report_id"
    " WHERE i.handed_off_at IS NULL AND i.next_attempt_at <= :now"
    " ORDER BY i.handoff_deadline, i.received_day, i.day_sequence"
    " LIMIT 1 FOR UPDATE OF i SKIP LOCKED"
)


class IntakeDispatcher:
    """Passes pending Reports to the Dedup_Service, earliest hand-off deadline first."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        handler: HandoffHandler,
        *,
        clock: Clock | None = None,
        retry_delay: timedelta = timedelta(seconds=30),
        max_retry_delay: timedelta = timedelta(minutes=10),
    ) -> None:
        if retry_delay <= timedelta(0) or max_retry_delay < retry_delay:
            raise ValueError("retry delays must be positive and max_retry_delay at least retry_delay")
        self._factory = factory
        self._handler = handler
        self.clock = clock or SystemClock()
        self._retry_delay = retry_delay
        self._max_retry_delay = max_retry_delay

    def _backoff(self, attempt: int) -> timedelta:
        return min(self._retry_delay * (2 ** min(attempt - 1, 20)), self._max_retry_delay)

    def dispatch_one(self) -> bool | None:
        """Hand off the most urgent ready Report.

        Returns ``True`` when handed off, ``False`` when the handler refused it, and ``None``
        when no Report is ready.
        """
        now = self.clock.now()
        callbacks: list[Callable[[], None]] = []
        with self._factory() as session, session.begin():
            row = session.execute(_CLAIM, {"now": now}).one_or_none()
            if row is None:
                return None
            attempt = row.attempts + 1
            handoff = Handoff(
                session,
                IntakeReport(
                    report_id=row.report_id,
                    reference_number=row.reference_number,
                    channel=ReportChannel(row.channel),
                    longitude=row.longitude,
                    latitude=row.latitude,
                    description=row.description,
                    reporter_user_id=row.reporter_user_id,
                    reporter_subject=row.reporter_subject,
                    submitted_at=to_sast(row.submitted_at),
                    received_at=to_sast(row.received_at),
                    tier=row.tier,
                    handoff_deadline=to_sast(row.handoff_deadline),
                    attempt=attempt,
                ),
            )
            try:
                with session.begin_nested():
                    self._handler(handoff)
            except Exception as exc:  # the handler is pluggable; any failure means "retry later"
                logger.warning("hand-off of Report %s failed (attempt %d)", row.report_id, attempt, exc_info=True)
                session.execute(
                    text(
                        "UPDATE report_intake SET attempts = :attempt, last_error = :error, next_attempt_at = :next"
                        " WHERE report_id = :id"
                    ),
                    {
                        "id": row.report_id,
                        "attempt": attempt,
                        "error": (f"{type(exc).__name__}: {exc}"[:_MAX_ERROR_LENGTH]) or type(exc).__name__,
                        "next": now + self._backoff(attempt),
                    },
                )
                return False
            session.execute(
                text(
                    "UPDATE report_intake SET attempts = :attempt, handed_off_at = :now, last_error = NULL"
                    " WHERE report_id = :id"
                ),
                {"id": row.report_id, "attempt": attempt, "now": now},
            )
            callbacks = list(handoff._after_commit)
        for callback in callbacks:
            try:
                callback()
            except Exception:
                logger.warning("after-commit callback of Report %s hand-off failed", row.report_id, exc_info=True)
        return True

    def dispatch(self, limit: int = 500) -> DispatchResult:
        """Hand off up to ``limit`` ready Reports."""
        handed_off = failed = 0
        for _ in range(limit):
            try:
                outcome = self.dispatch_one()
            except SQLAlchemyError:
                logger.exception("intake dispatch stopped by a database error; the next run resumes")
                break
            if outcome is None:
                break
            if outcome:
                handed_off += 1
            else:
                failed += 1
        return DispatchResult(handed_off=handed_off, failed=failed)

    def backlog(self) -> IntakeBacklog:
        """Pending Reports, how many are past their hand-off deadline, and the next deadline."""
        with self._factory() as session:
            row = session.execute(
                text(
                    "SELECT count(*) AS pending, count(*) FILTER (WHERE handoff_deadline < :now) AS overdue,"
                    " min(handoff_deadline) AS next_deadline FROM report_intake WHERE handed_off_at IS NULL"
                ),
                {"now": self.clock.now()},
            ).one()
        next_deadline = to_sast(row.next_deadline) if row.next_deadline is not None else None
        return IntakeBacklog(pending=row.pending, overdue=row.overdue, next_deadline=next_deadline)
