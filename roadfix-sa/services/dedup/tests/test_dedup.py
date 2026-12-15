"""Dedup_Service: merge into the nearest open Incident or create one (Requirements 5.1-5.4)."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from celery import Celery
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, Role, RoleBinding, principal_for
from roadfix_common.clock import ManualClock
from roadfix_common.config import AuthorityConfigService
from roadfix_dedup import (
    DEDUP_ACTOR,
    LOCK_CELL_DEGREES,
    DedupAction,
    DedupService,
    LinkedReporter,
    linked_reporters,
    neighbourhood_lock_keys,
)
from roadfix_geo_io.assignment import GeographicAssignmentService
from roadfix_geo_io.assignment.tasks import AssignmentTasks
from roadfix_reporting import IntakeDispatcher

ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
ORIGIN = (28.0473, -26.2041)  # (longitude, latitude), Johannesburg


def offset(metres_east: float = 0.0, metres_north: float = 0.0, origin: tuple[float, float] = ORIGIN) -> tuple[float, float]:
    """A point about the given metres east and north of ``origin`` (within centimetres at 100 m)."""
    longitude, latitude = origin
    metres_per_degree_lon = 111_320.0 * math.cos(math.radians(latitude))
    return longitude + metres_east / metres_per_degree_lon, latitude + metres_north / 110_574.0


def incident_of(factory: sessionmaker[Session], report_id: UUID) -> Any:
    with factory() as session:
        return session.execute(
            text(
                "SELECT i.id, i.status, i.linked_report_count, ST_Equals(i.location, r.location) AS at_report"
                " FROM report r JOIN incident i ON i.id = r.incident_id WHERE r.id = :id"
            ),
            {"id": report_id},
        ).one()


def audit_entries(factory: sessionmaker[Session], record_type: str, record_id: UUID) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT actor, action_type, previous_value, new_value FROM audit_log"
                " WHERE record_type = :type AND record_id = :id ORDER BY id"
            ),
            {"type": record_type, "id": str(record_id)},
        ).all()


def set_status(factory: sessionmaker[Session], incident_id: UUID, status: str, reason: str | None = None) -> None:
    with factory.begin() as session:
        session.execute(
            text("UPDATE incident SET status = :status, rejection_reason = :reason WHERE id = :id"),
            {"status": status, "reason": reason, "id": incident_id},
        )


def test_first_report_creates_a_received_incident_at_its_location(
    submit: Callable[..., UUID], factory: sessionmaker[Session], created: list[UUID]
):
    report_id = submit(ORIGIN, reporter_subject="citizen-1")

    incident = incident_of(factory, report_id)
    assert (incident.status, incident.linked_report_count, incident.at_report) == ("received", 1, True)
    assert created == [incident.id]  # geographic assignment triggered after commit
    [create] = audit_entries(factory, "incident", incident.id)
    assert (create.actor, create.action_type, create.previous_value) == (DEDUP_ACTOR, "create", None)
    assert create.new_value["first_report_id"] == str(report_id)
    assert create.new_value["linked_report_count"] == 1
    link = audit_entries(factory, "report", report_id)[-1]
    assert link.new_value == {"incident_id": str(incident.id), "dedup": "created"}
    with factory() as session:
        assert linked_reporters(session, incident.id) == [LinkedReporter(user_id=None, subject="citizen-1")]


def test_report_merges_into_the_nearest_open_incident_within_merge_distance(
    submit: Callable[..., UUID], factory: sessionmaker[Session], created: list[UUID]
):
    west = incident_of(factory, submit(ORIGIN)).id
    east = incident_of(factory, submit(offset(metres_east=20))).id  # 20 m > 15 m: a second Incident
    assert west != east

    # 12 m from the west Incident and 8 m from the east one: both within 15 m, east is nearer.
    merged = submit(offset(metres_east=12), reporter_subject="citizen-2")

    incident = incident_of(factory, merged)
    assert (incident.id, incident.linked_report_count) == (east, 2)
    assert created == [west, east]  # a merge triggers no new assignment
    change = audit_entries(factory, "incident", east)[-1]
    assert (change.actor, change.action_type) == (DEDUP_ACTOR, "change")
    assert change.previous_value == {"linked_report_count": 1}
    assert change.new_value["linked_report_count"] == 2
    assert change.new_value["merged_report_id"] == str(merged)
    assert change.new_value["reporter_subject"] == "citizen-2"
    assert Decimal(str(change.new_value["merge_distance_m"])) == Decimal(15)
    assert Decimal(7.5) < Decimal(str(change.new_value["distance_m"])) < Decimal(8.5)
    with factory() as session:
        assert linked_reporters(session, east) == [LinkedReporter(user_id=None, subject="citizen-2")]


def test_report_beyond_merge_distance_or_near_only_closed_incidents_creates_an_incident(
    submit: Callable[..., UUID], factory: sessionmaker[Session], created: list[UUID]
):
    first = incident_of(factory, submit(ORIGIN)).id
    far = incident_of(factory, submit(offset(metres_north=16)))
    assert far.id != first and far.status == "received"

    set_status(factory, first, "rejected", "duplicate")
    near_rejected = incident_of(factory, submit(offset(metres_east=-5)))
    assert near_rejected.id not in (first, far.id)
    assert (near_rejected.linked_report_count, near_rejected.at_report) == (1, True)
    assert len(created) == 3


def test_routed_incident_uses_its_authoritys_merge_distance_in_force_at_creation(
    submit: Callable[..., UUID], factory: sessionmaker[Session], clock: ManualClock, audit: AuditLog
):
    with factory.begin() as session:
        session.execute(
            text("INSERT INTO authority (id, name, authority_type) VALUES ('JRA', 'Johannesburg Roads Agency', 'metro road agency')")
        )
    config = AuthorityConfigService(factory, AccessControl(factory, audit))
    config.save(ADMIN, "JRA", {"merge_distance_m": 40})
    clock.advance(timedelta(minutes=1))
    routed = incident_of(factory, submit(ORIGIN)).id
    with factory.begin() as session:
        session.execute(text("UPDATE incident SET authority_id = 'JRA' WHERE id = :id"), {"id": routed})
    unrouted = incident_of(factory, submit(offset(metres_east=500))).id
    clock.advance(timedelta(minutes=1))
    config.save(ADMIN, "JRA", {"merge_distance_m": 10})  # later changes do not apply (18.5)

    merged = incident_of(factory, submit(offset(metres_north=30)))
    not_merged = incident_of(factory, submit(offset(metres_east=500, metres_north=30)))

    assert (merged.id, merged.linked_report_count) == (routed, 2)
    assert not_merged.id != unrouted  # 30 m exceeds the 15 m Platform default of an unrouted Incident
    assert Decimal(str(audit_entries(factory, "incident", routed)[-1].new_value["merge_distance_m"])) == Decimal(40)


def test_redelivered_handoff_changes_nothing(
    submit: Callable[..., UUID], factory: sessionmaker[Session], dedup: DedupService
):
    report_id = submit(ORIGIN)
    incident = incident_of(factory, report_id)
    with factory() as session:
        before = session.execute(text("SELECT count(*) FROM audit_log")).scalar_one()

    with factory.begin() as session:
        outcome = dedup.deduplicate(session, report_id)

    assert (outcome.action, outcome.incident_id, outcome.linked_report_count) == (
        DedupAction.ALREADY_LINKED,
        incident.id,
        1,
    )
    with factory() as session:
        assert session.execute(text("SELECT count(*) FROM audit_log")).scalar_one() == before
        assert session.execute(text("SELECT count(*) FROM incident")).scalar_one() == 1


def test_linked_report_count_follows_relinked_reports(submit: Callable[..., UUID], factory: sessionmaker[Session]):
    a = submit(ORIGIN)
    b = submit(offset(metres_east=5))
    c = submit(offset(metres_east=300))
    first, second = incident_of(factory, a).id, incident_of(factory, c).id

    with factory.begin() as session:  # what a Triage_Officer merge does with the Reports (5.7)
        session.execute(text("UPDATE report SET incident_id = :to WHERE id IN (:a, :b)"), {"to": second, "a": a, "b": b})
        counts = dict(
            session.execute(
                text("SELECT id, linked_report_count FROM incident WHERE id IN (:x, :y)"), {"x": first, "y": second}
            ).all()
        )
    assert counts == {first: 0, second: 3}


def test_new_incident_is_geographically_assigned_after_the_handoff_commits(
    factory: sessionmaker[Session], audit: AuditLog, clock: ManualClock, receive: Callable[..., UUID]
):
    app = Celery("roadfix-dedup-test", set_as_current=False)
    app.conf.update(task_always_eager=True, task_eager_propagates=True)
    assignment = AssignmentTasks(app, GeographicAssignmentService(factory, AccessControl(factory, audit)))
    dedup = DedupService(audit, clock=clock, on_incident_created=assignment.enqueue_assignment)
    report_id = receive(ORIGIN)

    assert IntakeDispatcher(factory, dedup.handle, clock=clock).dispatch_one() is True

    with factory() as session:
        row = session.execute(
            text(
                "SELECT i.geo_boundary_version, i.is_unlocated FROM report r JOIN incident i ON i.id = r.incident_id"
                " WHERE r.id = :id"
            ),
            {"id": report_id},
        ).one()
    # No boundaries are loaded, so the assignment job ran and flagged the Incident unlocated.
    assert row.geo_boundary_version is not None and row.is_unlocated


@pytest.mark.parametrize("metres", [(99.0, 0.0), (0.0, 99.0), (-70.0, 70.0), (70.0, -70.0)])
def test_reports_within_100_m_share_a_neighbourhood_lock(metres: tuple[float, float]):
    for base in (ORIGIN, (18.4241, -33.9249), (37.86, -46.88)):  # Johannesburg, Cape Town, Marion Island
        # Start just west/south of a cell corner so the pair straddles cell edges.
        corner = (
            (base[0] // LOCK_CELL_DEGREES) * LOCK_CELL_DEGREES - 1e-7,
            (base[1] // LOCK_CELL_DEGREES) * LOCK_CELL_DEGREES - 1e-7,
        )
        other = offset(*metres, origin=corner)
        assert set(neighbourhood_lock_keys(*corner)) & set(neighbourhood_lock_keys(*other))
