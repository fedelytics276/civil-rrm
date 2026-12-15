"""Pure checks of Work_Order requests, assignees and Incident eligibility (10.1, 10.2, 10.8, 24.11)."""

from __future__ import annotations

from datetime import date, datetime
from uuid import uuid4

import pytest
from roadfix_common.clock import SAST
from roadfix_common.domain import IncidentStatus, WorkPackageStatus
from roadfix_risk.planning import WorkPackage
from roadfix_work_orders.service import (
    Assignee,
    SelectedIncident,
    WorkOrderErrorCode,
    WorkOrderFailureReason,
    WorkOrderInvalid,
    WorkOrderRequest,
    assignee_errors,
    validate_work_order_request,
    work_order_failures,
    work_package_errors,
)

Code = WorkOrderErrorCode
Reason = WorkOrderFailureReason
TODAY = date(2026, 6, 1)


def codes(request: WorkOrderRequest) -> list[tuple[str, WorkOrderErrorCode]]:
    with pytest.raises(WorkOrderInvalid) as invalid:
        validate_work_order_request(request)
    return [(e.field, e.code) for e in invalid.value.errors]


def test_request_accepts_one_to_hundred_incidents_or_a_package():
    contractor = uuid4()
    ids = [uuid4() for _ in range(100)]
    parsed = validate_work_order_request(WorkOrderRequest(incident_ids=ids, contractor_id=contractor))
    assert (parsed.incident_ids, parsed.work_package_id, parsed.contractor_id) == (tuple(ids), None, contractor)
    package = uuid4()
    parsed = validate_work_order_request(WorkOrderRequest(work_package_id=package, contractor_id=contractor))
    assert (parsed.incident_ids, parsed.work_package_id) == (None, package)


def test_request_names_each_failing_field():
    one = uuid4()
    assert codes(WorkOrderRequest()) == [("incident_ids", Code.SELECTION), ("contractor_id", Code.MISSING_ASSIGNEE)]
    assert codes(WorkOrderRequest(incident_ids=[one], work_package_id=uuid4(), contractor_id=uuid4())) == [
        ("work_package_id", Code.SELECTION)
    ]
    assert codes(WorkOrderRequest(incident_ids=[], contractor_id=uuid4())) == [("incident_ids", Code.INCIDENT_COUNT)]
    too_many = [uuid4() for _ in range(101)]
    assert codes(WorkOrderRequest(incident_ids=too_many, contractor_id=uuid4())) == [
        ("incident_ids", Code.INCIDENT_COUNT)
    ]
    assert codes(WorkOrderRequest(incident_ids=[one, one])) == [
        ("incident_ids", Code.DUPLICATE_INCIDENTS),
        ("contractor_id", Code.MISSING_ASSIGNEE),
    ]


def contractor(**changes: object) -> Assignee:
    values: dict[str, object] = {"contractor_id": uuid4(), "name": "Acme Roads", "is_in_house": False, "authority_id": None}
    values.update(changes)
    return Assignee(**values)  # type: ignore[arg-type]


def test_accreditation_must_cover_the_assignment_date():
    covered = contractor(accreditation_id=uuid4(), latest_expiry=TODAY, next_start=date(2025, 6, 1))
    assert assignee_errors(covered, covered.contractor_id, "JRA", TODAY) == []

    for assignee, detail in [
        (contractor(), "it has no accreditation record"),
        (contractor(latest_expiry=date(2026, 5, 31)), "its accreditation expired on 2026-05-31"),
        (contractor(latest_expiry=date(2027, 1, 1), next_start=date(2026, 6, 2)), "its accreditation starts on 2026-06-02"),
    ]:
        [error] = assignee_errors(assignee, assignee.contractor_id, "JRA", TODAY)
        assert (error.field, error.code) == ("contractor_id", Code.NOT_ACCREDITED)
        assert error.message == f"Contractor Acme Roads is not currently accredited: {detail}"


def test_in_house_team_needs_no_accreditation_but_must_be_own_authority():
    team = contractor(is_in_house=True, authority_id="JRA", name="JRA Crew 1")
    assert assignee_errors(team, team.contractor_id, "JRA", TODAY) == []
    [error] = assignee_errors(team, team.contractor_id, "CPT", TODAY)
    assert error.code is Code.IN_HOUSE_TEAM_OF_OTHER_AUTHORITY
    unknown = uuid4()
    [error] = assignee_errors(None, unknown, "JRA", TODAY)
    assert error.code is Code.UNKNOWN_ASSIGNEE and str(unknown) in error.message


def package(members: int, *, authority: str = "JRA", status: WorkPackageStatus = WorkPackageStatus.OPEN) -> WorkPackage:
    at = datetime(2026, 6, 1, tzinfo=SAST)
    return WorkPackage(
        work_package_id=uuid4(),
        authority_id=authority,
        status=status,
        distance_m=100,
        created_by="rm",
        created_at=at,
        closed_at=at if status is WorkPackageStatus.CLOSED else None,
        incident_ids=tuple(uuid4() for _ in range(members)),
    )


def test_work_package_must_be_open_own_and_at_most_hundred_incidents():
    ok = package(100)
    assert work_package_errors(ok, ok.work_package_id, "JRA") == []
    unknown = uuid4()
    assert [e.code for e in work_package_errors(None, unknown, "JRA")] == [Code.UNKNOWN_WORK_PACKAGE]
    assert [e.code for e in work_package_errors(ok, ok.work_package_id, "CPT")] == [Code.WORK_PACKAGE_OTHER_AUTHORITY]
    closed_large = package(101, status=WorkPackageStatus.CLOSED)
    assert [e.code for e in work_package_errors(closed_large, closed_large.work_package_id, "JRA")] == [
        Code.WORK_PACKAGE_CLOSED,
        Code.INCIDENT_COUNT,
    ]


def test_failures_list_every_ineligible_incident_with_all_reasons():
    ok, missing, foreign, unrouted, received, busy, awaiting = (uuid4() for _ in range(7))
    other_order = uuid4()
    found = {
        ok: SelectedIncident(ok, "JRA", IncidentStatus.ASSIGNED),
        foreign: SelectedIncident(foreign, "CPT", IncidentStatus.ASSIGNED, awaiting_confirmation=True),
        unrouted: SelectedIncident(unrouted, None, IncidentStatus.VERIFIED),
        received: SelectedIncident(received, "JRA", IncidentStatus.RECEIVED),
        busy: SelectedIncident(busy, "JRA", IncidentStatus.SCHEDULED, open_work_order_id=other_order),
        awaiting: SelectedIncident(awaiting, "JRA", IncidentStatus.VERIFIED, awaiting_confirmation=True),
    }
    selection = [ok, missing, foreign, unrouted, received, busy, awaiting]
    failures = work_order_failures(selection, "JRA", found)
    assert [(f.incident_id, f.reasons) for f in failures] == [
        (missing, (Reason.NOT_FOUND,)),
        (foreign, (Reason.OTHER_AUTHORITY,)),
        (unrouted, (Reason.OTHER_AUTHORITY,)),
        (received, (Reason.NOT_ELIGIBLE_STATUS,)),
        (busy, (Reason.NOT_ELIGIBLE_STATUS, Reason.ON_OPEN_WORK_ORDER)),
        (awaiting, (Reason.AWAITING_CONFIRMATION,)),
    ]
    by_id = {f.incident_id: f for f in failures}
    assert by_id[received].status is IncidentStatus.RECEIVED and by_id[busy].work_order_id == other_order
    assert by_id[foreign].status is None and by_id[foreign].work_order_id is None
    assert "A Triage_Officer must confirm the Incident before dispatch" in by_id[awaiting].message
    assert work_order_failures([ok], "JRA", found) == ()
