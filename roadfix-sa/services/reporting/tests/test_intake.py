"""Durable intake queue: tiered hand-off deadlines and the hand-off to the Dedup_Service
(Requirements 19.3, 19.4, 19.5).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from celery import Celery
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain import ReportChannel, ReportLocationSource
from roadfix_reporting import GeoPoint, Handoff, IntakeDispatcher, NewReport, ReportingService
from roadfix_reporting.tasks import DISPATCH_INTAKE_TASK, IntakeTasks

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)


def call_centre(service: ReportingService, key: str) -> UUID:
    return service.create(
        NewReport(
            channel=ReportChannel.CALL_CENTRE,
            location=GeoPoint(longitude=28.05, latitude=-26.2),
            location_source=ReportLocationSource.CAPTURED_BY_OPERATOR,
            actor="call_centre:agent-7",
            idempotency_key=key,
            captured_by="agent-7",
        )
    ).report_id


def set_day_count(factory: sessionmaker[Session], day: str, received: int) -> None:
    with factory() as session, session.begin():
        session.execute(
            text("INSERT INTO report_intake_day (received_day, received_count) VALUES (CAST(:day AS date), :n)"),
            {"day": day, "n": received},
        )


def intake(factory: sessionmaker[Session], report_id: UUID) -> Any:
    with factory() as session:
        return session.execute(
            text(
                "SELECT day_sequence, tier, handoff_deadline, handed_off_at, attempts, last_error, next_attempt_at"
                " FROM report_intake WHERE report_id = :id"
            ),
            {"id": report_id},
        ).one()


def test_handoff_deadline_follows_the_days_report_count(
    service: ReportingService, factory: sessionmaker[Session], clock: ManualClock
):
    set_day_count(factory, "2026-06-01", 49_999)
    tier_1, tier_2 = call_centre(service, "a"), call_centre(service, "b")
    with factory() as session, session.begin():
        session.execute(text("UPDATE report_intake_day SET received_count = 250000 WHERE received_day = '2026-06-01'"))
    tier_3 = call_centre(service, "c")
    clock.set(datetime(2026, 6, 2, 0, 0, 1, tzinfo=SAST))  # a new SAST day starts again at tier 1
    next_day = call_centre(service, "d")

    rows = {name: intake(factory, rid) for name, rid in
            {"t1": tier_1, "t2": tier_2, "t3": tier_3, "next": next_day}.items()}
    assert (rows["t1"].day_sequence, rows["t1"].tier, rows["t1"].handoff_deadline) == (50_000, 1, START + timedelta(minutes=5))
    assert (rows["t2"].day_sequence, rows["t2"].tier, rows["t2"].handoff_deadline) == (50_001, 2, START + timedelta(minutes=60))
    assert (rows["t3"].day_sequence, rows["t3"].tier, rows["t3"].handoff_deadline) == (250_001, 3, START + timedelta(hours=24))
    assert (rows["next"].day_sequence, rows["next"].tier) == (1, 1)


def test_reports_are_handed_off_earliest_deadline_first_with_the_handlers_work(
    service: ReportingService, factory: sessionmaker[Session], clock: ManualClock
):
    set_day_count(factory, "2026-06-01", 250_000)
    late = call_centre(service, "tier-3")  # due in 24 h
    clock.set(datetime(2026, 6, 2, 8, 0, tzinfo=SAST))
    urgent = call_centre(service, "tier-1")  # next day, due in 5 minutes

    seen: list[UUID] = []
    committed: list[UUID] = []

    def dedup(handoff: Handoff) -> None:
        report = handoff.report
        seen.append(report.report_id)
        assert report.channel is ReportChannel.CALL_CENTRE and report.attempt == 1
        assert (report.longitude, report.latitude) == (28.05, -26.2)
        incident = handoff.session.execute(
            text("INSERT INTO incident (location) VALUES (ST_SetSRID(ST_MakePoint(:x, :y), 4326)) RETURNING id"),
            {"x": report.longitude, "y": report.latitude},
        ).scalar_one()
        handoff.session.execute(
            text("UPDATE report SET incident_id = :incident WHERE id = :id"), {"incident": incident, "id": report.report_id}
        )
        handoff.after_commit(lambda: committed.append(report.report_id))

    dispatcher = IntakeDispatcher(factory, dedup, clock=clock)
    assert dispatcher.backlog().pending == 2
    result = dispatcher.dispatch()
    assert (result.handed_off, result.failed) == (2, 0)
    assert seen == committed == [urgent, late]
    assert intake(factory, urgent).handed_off_at == clock.now()
    assert dispatcher.backlog().pending == 0
    assert dispatcher.dispatch().handed_off == 0  # each Report is handed off once
    with factory() as session:
        linked = session.execute(text("SELECT count(*) FROM report WHERE incident_id IS NOT NULL")).scalar_one()
    assert linked == 2


def test_a_failed_handoff_is_rolled_back_and_retried_without_loss(
    service: ReportingService, factory: sessionmaker[Session], clock: ManualClock
):
    report_id = call_centre(service, "retry")
    calls: list[int] = []

    def flaky(handoff: Handoff) -> None:
        calls.append(handoff.report.attempt)
        handoff.session.execute(text("UPDATE report SET description = 'partial work' WHERE id = :id"), {"id": handoff.report.report_id})
        if len(calls) == 1:
            raise RuntimeError("Dedup_Service unavailable")

    dispatcher = IntakeDispatcher(factory, flaky, clock=clock, retry_delay=timedelta(seconds=30))
    assert dispatcher.dispatch().failed == 1
    row = intake(factory, report_id)
    assert (row.attempts, row.handed_off_at, row.last_error) == (1, None, "RuntimeError: Dedup_Service unavailable")
    assert row.next_attempt_at == START + timedelta(seconds=30)
    with factory() as session:
        assert session.execute(text("SELECT description FROM report WHERE id = :id"), {"id": report_id}).scalar_one() is None

    assert dispatcher.dispatch().handed_off == 0  # backing off
    clock.advance(timedelta(minutes=6))
    backlog = dispatcher.backlog()
    assert (backlog.pending, backlog.overdue) == (1, 1)
    assert dispatcher.dispatch().handed_off == 1
    assert calls == [1, 2]
    assert intake(factory, report_id).attempts == 2


def test_celery_task_dispatches_after_receipt(factory: sessionmaker[Session], clock: ManualClock, service: ReportingService):
    handed: list[UUID] = []
    app = Celery("roadfix-test", set_as_current=False)
    app.conf.update(task_always_eager=True, task_eager_propagates=True)
    tasks = IntakeTasks(app, IntakeDispatcher(factory, lambda h: handed.append(h.report.report_id), clock=clock))
    assert app.conf.beat_schedule[DISPATCH_INTAKE_TASK]["schedule"] == 10.0

    report_id = call_centre(service, "eager")
    assert tasks.notify_received(report_id)
    assert handed == [report_id]
    with pytest.raises(ValueError):
        IntakeTasks(app, tasks.dispatcher, interval=timedelta(minutes=5))
