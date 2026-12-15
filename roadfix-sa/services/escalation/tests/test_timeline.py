"""Pure SLA and escalation deadlines (Requirements 6.10, 8.1-8.5)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from roadfix_common.clock import SAST
from roadfix_common.domain import EscalationTier, Severity
from roadfix_common.working_days import WorkingDayCalendar
from roadfix_escalation import (
    dispute_escalation_due_at,
    due_tiers,
    is_sla_breached,
    repair_sla_hours,
    tier_due_at,
    tier_reached,
)

ASSIGNED = datetime(2026, 6, 1, 10, 0, tzinfo=SAST)


def test_tiers_fall_due_one_acknowledgement_sla_period_apart() -> None:
    assert [tier_due_at(ASSIGNED, 24, t) for t in EscalationTier] == [
        ASSIGNED + timedelta(hours=24),
        ASSIGNED + timedelta(hours=48),
        ASSIGNED + timedelta(hours=72),
    ]
    just_before = ASSIGNED + timedelta(hours=24) - timedelta(seconds=1)
    assert tier_reached(ASSIGNED, 24, just_before) is None
    assert tier_reached(ASSIGNED, 24, ASSIGNED + timedelta(hours=24)) is EscalationTier.ROADS_MANAGER
    assert tier_reached(ASSIGNED, 24, ASSIGNED + timedelta(hours=71)) is EscalationTier.HEAD_OF_DEPARTMENT
    assert tier_reached(ASSIGNED, 24, ASSIGNED + timedelta(days=30)) is EscalationTier.WAR_ROOM


def test_due_tiers_skips_reached_levels_and_catches_up_in_order() -> None:
    late = ASSIGNED + timedelta(hours=80)
    assert [t for t, _ in due_tiers(ASSIGNED, 24, 0, late)] == list(EscalationTier)
    assert [t for t, _ in due_tiers(ASSIGNED, 24, 1, late)] == [EscalationTier.HEAD_OF_DEPARTMENT, EscalationTier.WAR_ROOM]
    assert due_tiers(ASSIGNED, 24, 3, late) == []


@pytest.mark.parametrize(
    ("severity", "snapshot", "expected"),
    [
        (Severity.CRITICAL, None, 72),
        (Severity.HIGH, None, 168),
        (Severity.MEDIUM, None, 720),
        (Severity.LOW, None, None),
        (Severity.LOW, {"repair_sla_low_hours": 2_160}, 2_160),
        (Severity.HIGH, {"repair_sla_high_hours": 100}, 100),
    ],
)
def test_repair_sla_uses_snapshot_else_platform_default(
    severity: Severity, snapshot: dict[str, int] | None, expected: int | None
) -> None:
    assert repair_sla_hours(snapshot, severity) == expected


def test_breach_is_measured_from_verification_and_kept_after_late_repair() -> None:
    verified = ASSIGNED
    due = verified + timedelta(hours=72)
    assert not is_sla_breached(verified, 72, now=due - timedelta(seconds=1))
    assert is_sla_breached(verified, 72, now=due)
    assert not is_sla_breached(verified, 72, now=due + timedelta(days=9), repaired_at=due - timedelta(minutes=1))
    assert is_sla_breached(verified, 72, now=due + timedelta(days=9), repaired_at=due + timedelta(minutes=1))


def test_dispute_escalation_skips_weekends_and_public_holidays() -> None:
    calendar = WorkingDayCalendar()
    # Wednesday 10 June 2026; Youth Day (Tuesday 16 June) and the weekend are not working days.
    created = datetime(2026, 6, 10, 9, 30, tzinfo=SAST)
    assert dispute_escalation_due_at(created, calendar) == datetime(2026, 6, 18, 9, 30, tzinfo=SAST)
