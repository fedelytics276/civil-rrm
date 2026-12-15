"""Escalation_Service on PostGIS (Requirements 6.10, 8.2-8.5, 8.7).

Authorities, a Road_Segment and a verified High Incident are written on the shared
``db_connection`` (rolled back after each test). The Incident is verified at
:data:`VERIFIED_AT` and routed to ``JRA`` (acknowledgement SLA 24 h) at :data:`ASSIGNED_AT`;
``GT-ROADS`` has a 48 h acknowledgement SLA. High repair SLA is the 168 h Platform default.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from celery import Celery
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.config import AuthorityConfigService
from roadfix_common.domain import EscalationRecipient, EscalationTier, IncidentStatus, OwnershipDisputeResolution, Role
from roadfix_common.events import IncidentStatusChanged, InMemoryStatusChangeBus, StatusChangeCause
from roadfix_escalation import (
    EscalationNotification,
    EscalationService,
    InMemoryEscalationNotifier,
    create_escalation_router,
)
from roadfix_escalation.tasks import ESCALATE_UNACKNOWLEDGED_TASK, MARK_SLA_BREACHES_TASK, EscalationTasks
from roadfix_routing import DisputeResolutionRequest, DisputeService, OwnershipDisputeRequest, RoutingService

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)  # a Monday
VERIFIED_AT = START + timedelta(minutes=50)
ASSIGNED_AT = START + timedelta(hours=1)
BREACH_DUE = VERIFIED_AT + timedelta(hours=168)
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
WAR_ROOM = principal_for("war-room-1", [RoleBinding(Role.WAR_ROOM_OPERATOR)], mfa=True)
JRA_OFFICER = principal_for("to-JRA", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="JRA")], mfa=True)
JRA_MANAGER = principal_for("rm-JRA", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
GT_OFFICER = principal_for("to-GT", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="GT-ROADS")], mfa=True)
POINT = (28.1, -26.2)
HOUR = timedelta(hours=1)

Tier = EscalationTier
Recipient = EscalationRecipient


class FlakyNotifier(InMemoryEscalationNotifier):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    def notify(self, notification: EscalationNotification) -> None:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("notification gateway unavailable")
        super().notify(notification)


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def access(factory: sessionmaker[Session], clock: ManualClock) -> AccessControl:
    return AccessControl(factory, AuditLog(clock))


@pytest.fixture
def bus() -> InMemoryStatusChangeBus:
    return InMemoryStatusChangeBus()


@pytest.fixture
def notifier() -> InMemoryEscalationNotifier:
    return InMemoryEscalationNotifier()


@pytest.fixture
def service(
    factory: sessionmaker[Session], access: AccessControl, notifier: InMemoryEscalationNotifier
) -> EscalationService:
    return EscalationService(factory, access, notifier=notifier)


@pytest.fixture
def incident_id(db_connection: Connection, access: AccessControl, factory: sessionmaker[Session], clock: ManualClock) -> UUID:
    for authority_id, kind in (("JRA", "metro road agency"), ("GT-ROADS", "provincial roads department")):
        db_connection.execute(
            text("INSERT INTO authority (id, name, authority_type) VALUES (:id, :id, :kind)"),
            {"id": authority_id, "kind": kind},
        )
    config = AuthorityConfigService(factory, access)
    config.save(ADMIN, "JRA", {"acknowledgement_sla_hours": 24, "repair_sla_low_hours": 2_160})
    config.save(ADMIN, "GT-ROADS", {"acknowledgement_sla_hours": 48, "repair_sla_low_hours": 1_000})
    x = POINT[0] + 5 / (111_320.0 * math.cos(math.radians(POINT[1])))
    geometry = {"type": "LineString", "coordinates": [[x, POINT[1] - 0.001], [x, POINT[1] + 0.001]]}
    db_connection.execute(
        text(
            "INSERT INTO road_segment (id, owner_authority_id, geometry)"
            " VALUES ('M1', 'JRA', ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326))"
        ),
        {"geometry": json.dumps(geometry)},
    )
    new_id = uuid4()
    db_connection.execute(
        text(
            "INSERT INTO incident (id, status, severity, location, created_at, updated_at, verified_at)"
            " VALUES (:id, 'verified', 'High', ST_SetSRID(ST_MakePoint(:x, :y), 4326), :created, :created, :verified)"
        ),
        {"id": new_id, "x": POINT[0], "y": POINT[1], "created": START, "verified": VERIFIED_AT},
    )
    clock.set(ASSIGNED_AT)
    assert RoutingService(factory, access).route_incident(new_id).authority_id == "JRA"
    return new_id


def audit_new_values(factory: sessionmaker[Session], record_type: str, record_id: Any, key: str) -> list[Any]:
    with factory() as session:
        rows = session.execute(
            text("SELECT new_value FROM audit_log WHERE record_type = :type AND record_id = :id ORDER BY id"),
            {"type": record_type, "id": str(record_id)},
        ).scalars()
        return [v for v in rows if v and key in v]


def counts(result: Any) -> tuple[int, int, int]:
    return result.roads_manager, result.head_of_department, result.war_room


# --- Three-tier acknowledgement escalation (8.2-8.4) --------------------------------------------


def test_unacknowledged_incident_escalates_through_three_tiers(
    service: EscalationService,
    notifier: InMemoryEscalationNotifier,
    clock: ManualClock,
    factory: sessionmaker[Session],
    incident_id: UUID,
):
    clock.set(ASSIGNED_AT + 24 * HOUR - timedelta(seconds=1))
    assert counts(service.escalate_unacknowledged()) == (0, 0, 0)

    clock.set(ASSIGNED_AT + 24 * HOUR + timedelta(seconds=30))
    assert counts(service.escalate_unacknowledged()) == (1, 0, 0)
    status = service.incident_status(JRA_MANAGER, incident_id)
    assert (status.escalation_tier, status.next_tier_due_at) == (Tier.ROADS_MANAGER, ASSIGNED_AT + 48 * HOUR)
    [sent] = notifier.notifications
    assert (sent.recipient, sent.authority_id, sent.tier, sent.due_at) == (
        Recipient.ROADS_MANAGER, "JRA", Tier.ROADS_MANAGER, ASSIGNED_AT + 24 * HOUR
    )

    clock.set(ASSIGNED_AT + 48 * HOUR)
    assert counts(service.escalate_unacknowledged()) == (0, 1, 0)
    assert service.war_room_queue(WAR_ROOM).total == 0
    clock.set(ASSIGNED_AT + 72 * HOUR)
    assert counts(service.escalate_unacknowledged()) == (0, 0, 1)
    assert counts(service.escalate_unacknowledged()) == (0, 0, 0)

    assert [(n.recipient, n.authority_id) for n in notifier.notifications] == [
        (Recipient.ROADS_MANAGER, "JRA"),
        (Recipient.HEAD_OF_DEPARTMENT, "JRA"),
        (Recipient.WAR_ROOM, None),
    ]
    [item] = service.war_room_queue(WAR_ROOM).items
    assert (item.incident_id, item.authority_id, item.due_at) == (incident_id, "JRA", ASSIGNED_AT + 72 * HOUR)
    tiers = audit_new_values(factory, "incident", incident_id, "escalation_tier")
    assert [v["escalation_tier"] for v in tiers] == ["roads manager", "head of department", "war room"]

    # A late acknowledgement takes the Incident out of the War_Room escalation queue.
    ack = service.acknowledge(JRA_MANAGER, incident_id)
    assert (ack.escalation_tier, ack.acknowledged_by, ack.already_acknowledged) == (Tier.WAR_ROOM, "rm-JRA", False)
    assert service.war_room_queue(WAR_ROOM).total == 0


def test_acknowledgement_within_sla_stops_escalation(
    service: EscalationService, clock: ManualClock, factory: sessionmaker[Session], incident_id: UUID
):
    clock.set(ASSIGNED_AT + 2 * HOUR)
    with pytest.raises(AccessDenied):  # another Authority's Triage_Officer
        service.acknowledge(GT_OFFICER, incident_id)
    with pytest.raises(AccessDenied):  # War_Room_Operators do not acknowledge for an Authority
        service.acknowledge(WAR_ROOM, incident_id)
    ack = service.acknowledge(JRA_OFFICER, incident_id)
    assert (ack.acknowledged_at, ack.authority_id, ack.escalation_tier) == (ASSIGNED_AT + 2 * HOUR, "JRA", None)
    [entry] = audit_new_values(factory, "incident", incident_id, "acknowledged_by")
    assert entry["acknowledged_by"] == "to-JRA"

    clock.set(ASSIGNED_AT + 100 * HOUR)
    assert counts(service.escalate_unacknowledged()) == (0, 0, 0)
    again = service.acknowledge(JRA_MANAGER, incident_id)
    assert (again.already_acknowledged, again.acknowledged_by) == (True, "to-JRA")
    assert len(audit_new_values(factory, "incident", incident_id, "acknowledged_by")) == 1


def test_late_sweep_catches_up_every_due_tier_in_order(
    service: EscalationService, notifier: InMemoryEscalationNotifier, clock: ManualClock, incident_id: UUID
):
    clock.set(ASSIGNED_AT + 80 * HOUR)
    assert counts(service.escalate_unacknowledged()) == (1, 1, 1)
    assert [n.tier for n in notifier.notifications] == list(Tier)


# --- Reassignment (8.7) -------------------------------------------------------------------------


def test_reassignment_restarts_acknowledgement_and_keeps_repair_sla(
    factory: sessionmaker[Session],
    access: AccessControl,
    bus: InMemoryStatusChangeBus,
    clock: ManualClock,
    incident_id: UUID,
):
    service = EscalationService(factory, access, notifier=FlakyNotifier(failures=99))
    tasks = EscalationTasks(Celery("reassign-test"), service)
    tasks.subscribe(bus)
    clock.set(ASSIGNED_AT + 24 * HOUR)
    assert counts(service.escalate_unacknowledged()) == (1, 0, 0)  # notification left pending

    disputes = DisputeService(factory, access, publisher=bus)
    dispute = disputes.create_dispute(
        JRA_OFFICER, incident_id, OwnershipDisputeRequest(proposed_authority_id="GT-ROADS", reason="Provincial road")
    )
    reassigned_at = ASSIGNED_AT + 25 * HOUR
    clock.set(reassigned_at)
    disputes.resolve_dispute(WAR_ROOM, dispute.id, DisputeResolutionRequest(resolution=OwnershipDisputeResolution.REASSIGNED))

    # The pending escalation to JRA was cancelled on the reassignment event and is never sent.
    with factory() as session:
        cancelled = session.execute(text("SELECT cancelled_at FROM escalation_notification")).scalar_one()
    assert cancelled == reassigned_at
    service.notifier = InMemoryEscalationNotifier()
    assert service.deliver_notifications().delivered == 0
    [cancellation] = audit_new_values(factory, "incident", incident_id, "cancelled_escalation_notifications")
    assert cancellation["authority_id"] == "GT-ROADS"

    status = service.incident_status(WAR_ROOM, incident_id)
    assert (status.authority_id, status.acknowledgement_sla_hours, status.escalation_tier) == ("GT-ROADS", 48, None)
    assert status.next_tier_due_at == reassigned_at + 48 * HOUR
    clock.set(reassigned_at + 47 * HOUR)
    assert counts(service.escalate_unacknowledged()) == (0, 0, 0)
    clock.set(reassigned_at + 48 * HOUR)
    assert counts(service.escalate_unacknowledged()) == (1, 0, 0)
    assert [(n.recipient, n.authority_id) for n in service.notifier.notifications] == [(Recipient.ROADS_MANAGER, "GT-ROADS")]

    clock.set(BREACH_DUE)
    assert service.mark_sla_breaches().marked == 1
    assert service.incident_status(WAR_ROOM, incident_id).sla_breach_repair_due_at == BREACH_DUE


# --- SLA_Breach (8.5) ---------------------------------------------------------------------------


def test_sla_breach_is_marked_from_verification_and_persists_after_repair(
    service: EscalationService, clock: ManualClock, factory: sessionmaker[Session], incident_id: UUID
):
    clock.set(BREACH_DUE - timedelta(seconds=1))
    assert service.mark_sla_breaches().marked == 0
    clock.set(BREACH_DUE + timedelta(minutes=1))
    assert service.mark_sla_breaches().marked == 1
    assert service.mark_sla_breaches().marked == 0
    [entry] = audit_new_values(factory, "incident", incident_id, "sla_breach_marked_at")
    assert (entry["repair_sla_hours"], entry["severity"]) == (168, "High")

    with factory.begin() as session:
        session.execute(text("UPDATE incident SET status = 'repaired' WHERE id = :id"), {"id": incident_id})
    clock.advance(timedelta(days=3))
    assert service.mark_sla_breaches().marked == 0
    status = service.incident_status(WAR_ROOM, incident_id)
    assert (status.status, status.sla_breach_marked_at, status.sla_breach_repair_due_at) == (
        IncidentStatus.REPAIRED,
        BREACH_DUE + timedelta(minutes=1),
        BREACH_DUE,
    )


def test_repair_reported_after_the_deadline_is_marked_and_on_time_repair_is_not(
    service: EscalationService, clock: ManualClock, factory: sessionmaker[Session], incident_id: UUID
):
    clock.set(BREACH_DUE + 2 * HOUR)
    assert service.record_repair(incident_id, BREACH_DUE - HOUR) is False

    def repaired(at: datetime) -> IncidentStatusChanged:
        return IncidentStatusChanged(
            incident_id=incident_id,
            previous_status=IncidentStatus.SCHEDULED,
            new_status=IncidentStatus.REPAIRED,
            changed_at=at,
            actor="contractor-1",
            cause=StatusChangeCause.ROUTED,
            audit_entry_id=1,
        )

    service.on_status_changed(repaired(BREACH_DUE + HOUR))
    status = service.incident_status(WAR_ROOM, incident_id)
    assert (status.sla_breach_marked_at, status.sla_breach_repair_due_at) == (BREACH_DUE + 2 * HOUR, BREACH_DUE)
    [entry] = audit_new_values(factory, "incident", incident_id, "repaired_at")
    assert entry["repaired_at"] is not None


# --- Ownership dispute escalation (6.10) --------------------------------------------------------


def test_open_dispute_escalates_to_war_room_head_after_five_working_days(
    service: EscalationService,
    notifier: InMemoryEscalationNotifier,
    access: AccessControl,
    clock: ManualClock,
    factory: sessionmaker[Session],
    incident_id: UUID,
):
    created = datetime(2026, 6, 10, 9, 30, tzinfo=SAST)  # Wednesday; Youth Day is Tuesday 16 June
    clock.set(created)
    disputes = DisputeService(factory, access)
    dispute = disputes.create_dispute(
        JRA_OFFICER, incident_id, OwnershipDisputeRequest(proposed_authority_id="GT-ROADS", reason="Provincial road")
    )
    due = datetime(2026, 6, 18, 9, 30, tzinfo=SAST)
    clock.set(due - timedelta(seconds=1))
    assert service.escalate_disputes().escalated == 0
    clock.set(due)
    assert service.escalate_disputes().escalated == 1
    assert service.escalate_disputes().escalated == 0

    [sent] = [n for n in notifier.notifications if n.ownership_dispute_id is not None]
    assert (sent.recipient, sent.authority_id, sent.incident_id, sent.due_at) == (
        Recipient.WAR_ROOM_HEAD, None, incident_id, due
    )
    [entry] = audit_new_values(factory, "ownership_dispute", dispute.id, "escalated_to")
    assert (entry["escalated_to"], entry["working_days"]) == ("war room head", 5)
    with factory() as session:
        assert session.execute(
            text("SELECT escalated_at FROM ownership_dispute WHERE id = :id"), {"id": dispute.id}
        ).scalar_one() == due


# --- Celery wiring and API ----------------------------------------------------------------------


def test_celery_timers_run_on_the_injected_clock(service: EscalationService, clock: ManualClock, incident_id: UUID):
    app = Celery("escalation-test")
    app.conf.update(task_always_eager=True)
    tasks = EscalationTasks(app, service)
    assert {ESCALATE_UNACKNOWLEDGED_TASK, MARK_SLA_BREACHES_TASK} <= set(app.conf.beat_schedule)
    clock.set(BREACH_DUE)
    assert tasks.escalate_unacknowledged.apply().get()["war_room"] == 1
    assert tasks.mark_sla_breaches.apply().get()["marked"] == 1
    assert tasks.escalate_disputes.apply().get()["escalated"] == 0
    assert tasks.deliver_notifications.apply().get()["delivered"] == 0
    with pytest.raises(ValueError):
        EscalationTasks(Celery("slow"), service, interval=timedelta(minutes=15))


def test_api_status_codes(service: EscalationService, db_connection: Connection, incident_id: UUID):
    principal = {"current": JRA_MANAGER}
    app = FastAPI()
    app.include_router(create_escalation_router(service, current_principal=lambda: principal["current"]))
    client = TestClient(app)
    acknowledged = client.post(f"/incidents/{incident_id}/acknowledgement")
    assert (acknowledged.status_code, acknowledged.json()["authority_id"]) == (200, "JRA")
    assert client.post(f"/incidents/{uuid4()}/acknowledgement").status_code == 404
    status = client.get(f"/incidents/{incident_id}/escalation").json()
    assert status["acknowledged_by"] == "rm-JRA"

    received = uuid4()
    db_connection.execute(
        text(
            "INSERT INTO incident (id, status, location, authority_id)"
            " VALUES (:id, 'received', ST_SetSRID(ST_MakePoint(28.1, -26.2), 4326), 'JRA')"
        ),
        {"id": received},
    )
    assert client.post(f"/incidents/{received}/acknowledgement").status_code == 409
    principal["current"] = WAR_ROOM
    assert client.get("/escalations/war-room").json() == {"total": 0, "items": []}
