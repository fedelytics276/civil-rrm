"""Pure SLA and escalation deadlines (Requirements 6.10, 8.1-8.5, 8.7).

Every function takes the times it needs and returns times or decisions, so the timelines can
be checked with any clock. SLAs are elapsed calendar hours (8.1); the dispute escalation uses
South African working days (6.10).

* **Acknowledgement escalation (8.2-8.4).** Tier ``n`` (:class:`EscalationTier` level 1, 2, 3)
  is due ``n`` acknowledgement SLA periods after the current assignment's ``assigned_at``.
  A reassignment gives a new ``assigned_at`` and the new Authority's acknowledgement SLA, so the
  timeline restarts (8.7).
* **Repair SLA (8.5).** Due at ``verified_at`` plus the repair SLA of the Incident Severity. The
  SLA window is ``[verified_at, due)``: an Incident not repaired before ``due`` is breached.
  Reassignment never moves ``verified_at`` (8.7).
* **Ownership dispute (6.10).** Due 5 working days after the dispute's creation timestamp.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from roadfix_common.config import RANGE_FIELDS, repair_sla_field
from roadfix_common.domain import EscalationTier, Severity
from roadfix_common.working_days import WorkingDayCalendar

ACKNOWLEDGEMENT_SLA_FIELD = "acknowledgement_sla_hours"
DISPUTE_ESCALATION_WORKING_DAYS = 5
"""Requirement 6.10: an ownership dispute unresolved for 5 working days goes to the War_Room head."""
TIERS: tuple[EscalationTier, ...] = tuple(sorted(EscalationTier, key=lambda t: t.level))
FINAL_LEVEL = TIERS[-1].level


def tier_due_at(assigned_at: datetime, acknowledgement_sla_hours: int, tier: EscalationTier) -> datetime:
    """When ``tier`` falls due for an assignment that stays unacknowledged."""
    if acknowledgement_sla_hours < 1:
        raise ValueError("the acknowledgement SLA is at least 1 hour")
    return assigned_at + timedelta(hours=acknowledgement_sla_hours * tier.level)


def due_tiers(
    assigned_at: datetime, acknowledgement_sla_hours: int, reached_level: int, now: datetime
) -> list[tuple[EscalationTier, datetime]]:
    """Tiers above ``reached_level`` whose deadline is at or before ``now``, lowest first."""
    return [
        (tier, due)
        for tier in TIERS
        if tier.level > reached_level and (due := tier_due_at(assigned_at, acknowledgement_sla_hours, tier)) <= now
    ]


def tier_reached(assigned_at: datetime, acknowledgement_sla_hours: int, at: datetime) -> EscalationTier | None:
    """The highest tier due by ``at`` for an assignment unacknowledged until then."""
    reached = due_tiers(assigned_at, acknowledgement_sla_hours, 0, at)
    return reached[-1][0] if reached else None


def repair_sla_hours(snapshot: Mapping[str, Any] | None, severity: Severity) -> int | None:
    """Repair SLA of ``severity`` from an Incident's configuration snapshot (18.5).

    Without a snapshot value the Platform default applies (Medium 720 h, High 168 h, Critical
    72 h, 8.1 and 18.6); the Low repair SLA has no default, so ``None`` is returned.
    """
    field = repair_sla_field(severity)
    value = None if snapshot is None else snapshot.get(field)
    return int(value) if value is not None else RANGE_FIELDS[field].default


def repair_sla_due_at(verified_at: datetime, hours: int) -> datetime:
    if hours < 1:
        raise ValueError("the repair SLA is at least 1 hour")
    return verified_at + timedelta(hours=hours)


def is_sla_breached(verified_at: datetime, hours: int, *, now: datetime, repaired_at: datetime | None = None) -> bool:
    """Whether the Incident missed its repair SLA (8.5).

    A repaired Incident is breached if it was repaired at or after the deadline; an unrepaired
    one once ``now`` reaches the deadline. The result never changes back once true.
    """
    due = repair_sla_due_at(verified_at, hours)
    return (repaired_at if repaired_at is not None else now) >= due


def dispute_escalation_due_at(created_at: datetime, calendar: WorkingDayCalendar) -> datetime:
    """5 working days after the dispute's creation timestamp (6.10)."""
    return calendar.working_day_deadline(created_at, DISPUTE_ESCALATION_WORKING_DAYS)


__all__ = [
    "ACKNOWLEDGEMENT_SLA_FIELD",
    "DISPUTE_ESCALATION_WORKING_DAYS",
    "FINAL_LEVEL",
    "TIERS",
    "dispute_escalation_due_at",
    "due_tiers",
    "is_sla_breached",
    "repair_sla_due_at",
    "repair_sla_hours",
    "tier_due_at",
    "tier_reached",
]
