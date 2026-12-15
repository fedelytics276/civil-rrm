"""``POST /reports``, ``POST /reports/batch`` and ``GET /reports/{ref}`` on PostGIS
(Requirements 4.1-4.3, 4.6, 4.7, 4.10-4.12, 16.1, 19.3).

Authentication is replaced by an ``x-test-user`` header naming a principal; no header is an
anonymous reporter.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.auth import Role, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_reporting import InMemoryPhotoStore, ReportingService
from roadfix_reporting.api import create_reporting_router

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
CITIZEN_ID = UUID(int=42)
CITIZEN = principal_for("citizen-1", [], user_id=CITIZEN_ID)
OTHER_CITIZEN = principal_for("citizen-2", [])
TRIAGE = principal_for("to-jra", [RoleBinding(Role.TRIAGE_OFFICER, authority_id="JRA")], mfa=True)
PRINCIPALS = {p.subject: p for p in (CITIZEN, OTHER_CITIZEN, TRIAGE)}


@pytest.fixture
def client(service: ReportingService, factory: sessionmaker[Session]) -> Iterator[TestClient]:
    with factory() as session, session.begin():
        session.execute(text("INSERT INTO app_user (id, subject) VALUES (:id, 'citizen-1')"), {"id": CITIZEN_ID})
        session.execute(
            text("INSERT INTO authority (id, name, authority_type) VALUES ('JRA', 'Johannesburg Roads Agency', 'metro road agency')")
        )

    def optional(x_test_user: str | None = Header(None)) -> Any:
        return PRINCIPALS[x_test_user] if x_test_user else None

    app = FastAPI()
    app.include_router(create_reporting_router(service, optional_principal=optional))
    with TestClient(app) as test_client:
        yield test_client


def report_row(factory: sessionmaker[Session], reference: str) -> Any:
    with factory() as session:
        return session.execute(
            text(
                "SELECT r.id, r.channel, r.location_source, r.description, r.reporter_subject, r.reporter_user_id,"
                " ST_X(r.location) AS longitude, ST_Y(r.location) AS latitude, r.received_at, r.submitted_at,"
                " i.tier, i.day_sequence, i.handoff_deadline, i.handed_off_at"
                " FROM report r JOIN report_intake i ON i.report_id = r.id WHERE r.reference_number = :ref"
            ),
            {"ref": reference},
        ).one()


def count(factory: sessionmaker[Session], table: str) -> int:
    with factory() as session:
        return session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


def as_user(principal: Any) -> dict[str, str]:
    return {"x-test-user": principal.subject}


def test_anonymous_app_report_is_created_with_photos_intake_and_audit(
    client: TestClient,
    factory: sessionmaker[Session],
    photo_store: InMemoryPhotoStore,
    make_report: Callable[..., dict[str, Any]],
    make_photo: Callable[..., dict[str, str]],
):
    response = client.post("/reports", json=make_report(photos=[make_photo(), make_photo(gps=(28.05, -26.21))]))
    assert response.status_code == 201
    body = response.json()
    reference = body["reference_number"]
    assert body["status"] == "received" and body["already_received"] is False

    row = report_row(factory, reference)
    assert (row.channel, row.location_source, row.reporter_subject, row.reporter_user_id) == (
        "mobile app", "device GPS", None, None,
    )
    assert (row.longitude, row.latitude) == (28.0473, -26.2041)
    assert row.received_at == row.submitted_at == START
    assert (row.tier, row.day_sequence, row.handoff_deadline, row.handed_off_at) == (1, 1, START + timedelta(minutes=5), None)

    with factory() as session:
        photos = session.execute(
            text("SELECT position, storage_key, captured_at, ST_X(location) AS lon FROM report_photo WHERE report_id = :id ORDER BY position"),
            {"id": row.id},
        ).all()
        [entry] = session.execute(
            text("SELECT actor, action_type, new_value FROM audit_log WHERE record_type = 'report' AND record_id = :id"),
            {"id": str(row.id)},
        ).all()
    assert [p.position for p in photos] == [1, 2]
    assert photo_store.keys() == [p.storage_key for p in photos]
    assert photos[1].lon == pytest.approx(28.05)
    assert (entry.actor, entry.action_type) == ("reporting_service", "create")
    assert entry.new_value["reference_number"] == reference and entry.new_value["photo_count"] == 2

    status = client.get(f"/reports/{reference.lower()}").json()
    assert status["reference_number"] == reference and status["status"] == "received"
    assert status["passed_to_dedup"] is False and status["details"] is None
    assert client.get("/reports/RF-00000-00000").status_code == 404


def test_rejected_report_lists_each_field_and_creates_nothing(
    client: TestClient,
    factory: sessionmaker[Session],
    photo_store: InMemoryPhotoStore,
    make_report: Callable[..., dict[str, Any]],
    make_photo: Callable[..., dict[str, str]],
):
    response = client.post(
        "/reports", json=make_report(location=None, photos=[make_photo(), make_photo(gps=None)], description="x" * 501)
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "not created" in detail["message"]
    assert {e["field"] for e in detail["errors"]} == {"location", "photos[1]", "description"}
    assert count(factory, "report") == count(factory, "report_intake") == 0
    assert photo_store.keys() == []
    assert client.post("/reports", content=b"{not json", headers={"content-type": "application/json"}).status_code == 422


def test_registered_reporter_is_linked_and_only_they_see_the_details(
    client: TestClient, factory: sessionmaker[Session], make_report: Callable[..., dict[str, Any]]
):
    response = client.post("/reports", json=make_report(channel="lite web app"), headers=as_user(CITIZEN))
    reference = response.json()["reference_number"]
    row = report_row(factory, reference)
    assert (row.channel, row.reporter_subject, row.reporter_user_id) == ("lite web app", "citizen-1", CITIZEN_ID)

    own = client.get(f"/reports/{reference}", headers=as_user(CITIZEN)).json()
    assert own["details"]["channel"] == "lite web app" and own["details"]["photo_count"] == 1
    assert own["details"]["location"] == {"latitude": -26.2041, "longitude": 28.0473}
    assert client.get(f"/reports/{reference}", headers=as_user(OTHER_CITIZEN)).json()["details"] is None

    # Staff accounts do not hold report:submit.
    assert client.post("/reports", json=make_report(), headers=as_user(TRIAGE)).status_code == 403


def test_retried_upload_returns_the_report_already_created(
    client: TestClient, factory: sessionmaker[Session], make_report: Callable[..., dict[str, Any]]
):
    body = make_report(client_report_id=str(uuid4()))
    first = client.post("/reports", json=body)
    again = client.post("/reports", json=body)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["reference_number"] == first.json()["reference_number"]
    assert again.json()["already_received"] is True
    assert count(factory, "report") == 1


def test_offline_batch_is_uploaded_in_submission_order(
    client: TestClient,
    factory: sessionmaker[Session],
    clock: ManualClock,
    make_report: Callable[..., dict[str, Any]],
):
    ids = [str(uuid4()) for _ in range(4)]
    offline = [START - timedelta(hours=3 - i) for i in range(4)]
    items = [
        make_report(client_report_id=ids[i], submitted_at=offline[i].isoformat(), description=f"stored {i}")
        for i in range(4)
    ]
    items[2]["photos"] = []
    already = client.post("/reports", json=items[1])
    assert already.status_code == 201
    clock.advance(timedelta(seconds=30))

    response = client.post("/reports/batch", json={"reports": items}, headers=as_user(CITIZEN))
    assert response.status_code == 200
    results = response.json()["results"]
    assert [(r["index"], r["client_report_id"], r["outcome"]) for r in results] == [
        (0, ids[0], "created"),
        (1, ids[1], "already received"),
        (2, ids[2], "rejected"),
        (3, ids[3], "created"),
    ]
    assert results[1]["reference_number"] == already.json()["reference_number"]
    assert results[2]["reference_number"] is None and results[2]["errors"][0]["field"] == "photos"

    first, last = (report_row(factory, results[i]["reference_number"]) for i in (0, 3))
    assert (first.submitted_at, last.submitted_at) == (offline[0], offline[3])
    assert first.day_sequence < last.day_sequence
    assert first.description == "stored 0" and first.reporter_subject == "citizen-1"

    assert client.post("/reports/batch", json={"reports": [items[0]] * 21}).status_code == 422
    assert client.post("/reports/batch", json={"reports": []}).status_code == 422
