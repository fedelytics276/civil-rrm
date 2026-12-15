"""Unit tests for the Audit_Log library: canonical form, chained appends, purge and the endpoint.

Database tests use the shared PostGIS fixtures (``roadfix_testing.postgis``); each test's work
is rolled back.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import (
    ACTION_NOT_SAVED_MESSAGE,
    GENESIS_HASH,
    AuditActionType,
    AuditLog,
    AuditRecord,
    AuditWriteError,
    MissingAuditEntryError,
    audited_transaction,
    canonical_json,
    check_integrity,
    create_audit_router,
)
from roadfix_common.audit.canonical import parse_stored_json
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain.enums import Severity

START = datetime(2026, 3, 1, 10, 15, 30, 600000, tzinfo=SAST)


def _record(record_id: str = "i-1", **values: object) -> AuditRecord:
    return AuditRecord(
        actor="dedup",
        action_type=AuditActionType.CHANGE,
        record_type="incident",
        record_id=record_id,
        previous_value=values.get("previous_value", {"status": "received"}),
        new_value=values.get("new_value", {"status": "verified"}),
    )


# --- Canonical form (no database) ------------------------------------------------------------


def test_canonical_json_is_order_and_spelling_independent() -> None:
    a = canonical_json({"b": 1, "a": [1.0, Decimal("2.50"), True, None]})
    b = canonical_json({"a": [Decimal("1E+0"), 2.5, True, None], "b": Decimal("1.000")})
    assert a == b == '{"a":[1,2.5,true,null],"b":1}'
    assert canonical_json({"n": -0.0, "big": 10**30}) == '{"big":1E+30,"n":0}'
    assert canonical_json(Decimal("12345678901234567890123456789012")) == "12345678901234567890123456789012"


def test_canonical_json_converts_domain_types_and_refuses_unstorable_values() -> None:
    moment = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)
    value = {"severity": Severity.HIGH, "at": moment, "on": date(2026, 3, 1), "id": UUID(int=1)}
    assert canonical_json(value) == (
        '{"at":"2026-03-01T10:00:00+02:00","id":"00000000-0000-0000-0000-000000000001",'
        '"on":"2026-03-01","severity":"High"}'
    )
    for bad in (float("nan"), "a\x00b", {1: "x"}, {1, 2}, datetime(2026, 3, 1)):
        with pytest.raises((TypeError, ValueError)):
            canonical_json(bad)


def test_record_validation_follows_requirement_16_1() -> None:
    with pytest.raises(ValueError, match="create entry has no previous value"):
        AuditRecord(actor="a", action_type="create", record_type="incident", record_id="1", previous_value={})
    with pytest.raises(ValueError, match="delete entry has no new value"):
        AuditRecord(actor="a", action_type="delete", record_type="incident", record_id="1", new_value={})
    with pytest.raises(ValueError, match="actor"):
        AuditRecord(actor="", action_type="pay", record_type="incident", record_id="1")
    with pytest.raises(ValueError):
        AuditRecord(actor="a", action_type="update", record_type="incident", record_id="1")


# --- Database --------------------------------------------------------------------------------


@pytest.fixture
def audit() -> AuditLog:
    return AuditLog(ManualClock(START))


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


def test_appends_chain_from_genesis_and_round_trip_through_jsonb(db_connection: Connection, audit: AuditLog) -> None:
    tricky = {"cost": Decimal("1250.50"), "ratio": 0.1, "huge": 1e20, "text": "Ndlovu \u00e9 \U0001f6a7", "nested": [{}]}
    first = audit.append(db_connection, _record(new_value=tricky))
    audit.clock.advance(timedelta(seconds=5))
    second = audit.append(db_connection, _record("i-2"))
    assert first.prev_hash == GENESIS_HASH
    assert second.prev_hash == first.entry_hash
    assert second.id > first.id
    assert first.occurred_at == START.replace(microsecond=0)  # SAST, to the second
    stored = db_connection.execute(
        text("SELECT occurred_at, new_value::text FROM audit_log WHERE id = :id"), {"id": first.id}
    ).one()
    assert stored.occurred_at == START.replace(microsecond=0)
    assert canonical_json(parse_stored_json(stored.new_value)) == canonical_json(tricky)
    report = check_integrity(db_connection)
    assert report.intact and report.entries_checked == 2
    assert report.first_broken_entry_id is None


def test_audited_transaction_commits_change_and_entry_together(
    factory: sessionmaker[Session], audit: AuditLog, db_connection: Connection
) -> None:
    with audited_transaction(factory, audit) as tx:
        tx.session.execute(text("INSERT INTO authority (id, name, authority_type) VALUES ('A1', 'A1', 'SANRAL')"))
        tx.record(
            AuditRecord(actor="admin", action_type="create", record_type="authority", record_id="A1", new_value={"id": "A1"})
        )
    assert db_connection.scalar(text("SELECT count(*) FROM authority WHERE id = 'A1'")) == 1
    assert db_connection.scalar(text("SELECT count(*) FROM audit_log WHERE record_id = 'A1'")) == 1


def test_audited_transaction_rejects_action_when_no_entry_or_entry_fails(
    factory: sessionmaker[Session], audit: AuditLog, db_connection: Connection
) -> None:
    insert = text("INSERT INTO authority (id, name, authority_type) VALUES (:id, :id, 'SANRAL')")
    with pytest.raises(MissingAuditEntryError):
        with audited_transaction(factory, audit) as tx:
            tx.session.execute(insert, {"id": "A2"})
    # Make the database refuse this one entry (the DDL is rolled back with the test).
    db_connection.execute(text("ALTER TABLE audit_log ADD CONSTRAINT test_refuse_a3 CHECK (record_id <> 'A3')"))
    with pytest.raises(AuditWriteError) as excinfo:
        with audited_transaction(factory, audit) as tx:
            tx.session.execute(insert, {"id": "A3"})
            tx.record(AuditRecord(actor="admin", action_type="create", record_type="authority", record_id="A3"))
    assert str(excinfo.value) == ACTION_NOT_SAVED_MESSAGE
    assert db_connection.scalar(text("SELECT count(*) FROM authority WHERE id IN ('A2', 'A3')")) == 0
    assert db_connection.scalar(text("SELECT count(*) FROM audit_log")) == 0


def test_purge_keeps_young_entries_and_the_chain_verifiable(db_connection: Connection) -> None:
    clock = ManualClock(datetime(2015, 1, 1, tzinfo=SAST))
    audit = AuditLog(clock)
    old = [audit.append(db_connection, _record(f"old-{n}")) for n in range(3)]
    clock.set(datetime.now(SAST) - timedelta(days=1))
    young = audit.append(db_connection, _record("young"))
    clock.set(datetime.now(SAST))
    result = audit.purge_expired(db_connection, actor="retention-job")
    assert result.entries_removed == 3
    assert (result.first_removed_entry_id, result.last_removed_entry_id) == (old[0].id, old[-1].id)
    remaining = db_connection.scalars(text("SELECT id FROM audit_log ORDER BY id")).all()
    assert remaining == [young.id, result.purge_entry.id]
    report = check_integrity(db_connection)
    assert report.intact and report.entries_checked == 2


@pytest.fixture
def client(postgis_engine: Engine) -> Iterator[TestClient]:
    def require_auditor(role: str = "") -> None:
        if role != "auditor":
            raise HTTPException(status_code=403, detail="insufficient permission")

    app = FastAPI()
    app.include_router(create_audit_router(get_engine=lambda: postgis_engine, require_auditor=require_auditor))
    with TestClient(app) as test_client:
        yield test_client


def test_integrity_endpoint_requires_auditor_and_reports_chain_state(client: TestClient) -> None:
    assert client.get("/audit/integrity").status_code == 403
    response = client.get("/audit/integrity", params={"role": "auditor"})
    assert response.status_code == 200
    body = response.json()
    assert body["intact"] is True
    assert set(body) == {"intact", "entries_checked", "first_broken_entry_id", "first_broken_entry_timestamp"}
