"""Unit tests for per-Authority configuration (roadfix_common.config).

Validation and defaulting tests need no database. The rest use the shared PostGIS fixtures
(``roadfix_testing.postgis``); each test's work, including Audit_Log entries, is rolled back.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, Principal, Role, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.config import (
    DEFAULT_RISK_WEIGHTS,
    RANGE_FIELDS,
    AuthorityConfigService,
    AuthorityConfigValues,
    AuthorityNotFound,
    ConfigValidationError,
    RiskFactor,
    config_in_force,
    create_config_router,
    resolve,
    routing_blocked_authorities,
    snapshot_incident,
    validate_change,
)
from roadfix_common.domain.enums import Severity

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
CPT = "CPT-TRA"
JHB = "JHB-JRA"
MANDATORY = {"acknowledgement_sla_hours": 24, "repair_sla_low_hours": 2_160}


def _field_errors(change: dict[str, Any], current: AuthorityConfigValues | None = None) -> dict[str, str | None]:
    with pytest.raises(ConfigValidationError) as caught:
        validate_change(current or AuthorityConfigValues(), change)
    return {e.field: e.allowed_range for e in caught.value.errors}


# --- Validation and defaults (no database) -------------------------------------------------------


def test_unconfigured_authority_takes_platform_defaults_and_is_routing_blocked() -> None:
    effective = resolve(AuthorityConfigValues())
    assert effective.repair_sla_hours(Severity.CRITICAL) == 72
    assert effective.repair_sla_hours(Severity.HIGH) == 168
    assert effective.repair_sla_hours(Severity.MEDIUM) == 720
    assert effective.merge_distance_m == Decimal(15)
    assert effective.inspection_sample_rate_pct == Decimal(10)
    assert effective.warranty_period_months == 12
    assert effective.risk_weights == dict(DEFAULT_RISK_WEIGHTS)
    assert (effective.proximity_distance_m, effective.signal_source_rate_limit_per_s) == (500, 100)
    assert (effective.review_threshold, effective.auto_verify_threshold) == (50, 90)
    assert effective.auto_verification_enabled is False
    assert (effective.waiting_period_days, effective.expiry_period_days) == (7, 30)
    assert effective.detection_gap_fraction_pct == Decimal(50)
    assert effective.raw_imagery_retention_days == 30
    assert effective.missing == ("acknowledgement_sla_hours", "repair_sla_low_hours")
    assert effective.routing_blocked


@pytest.mark.parametrize("name", sorted(RANGE_FIELDS))
def test_each_range_accepts_its_bounds_and_rejects_values_just_outside(name: str) -> None:
    spec = RANGE_FIELDS[name]
    # Thresholds are checked against each other; SLA changes must keep the mandatory SLAs set.
    companions = {"review_threshold": {"auto_verify_threshold": 100}, "auto_verify_threshold": {"review_threshold": 1}}
    extra = {**(MANDATORY if spec.sla else {}), **companions.get(name, {})}
    for bound in (spec.minimum, spec.maximum):
        assert getattr(validate_change(AuthorityConfigValues(), {**extra, name: bound}), name) == bound
    for outside in (spec.minimum - 1, spec.maximum + 1):
        errors = _field_errors({**extra, name: outside})
        assert errors[name] == spec.allowed_range()


def test_whole_change_is_rejected_naming_every_failing_value() -> None:
    current = validate_change(AuthorityConfigValues(), {**MANDATORY, "merge_distance_m": 20})
    errors = _field_errors(
        {
            "acknowledgement_sla_hours": 721,
            "merge_distance_m": 30,  # valid, but not applied because the change fails
            "warranty_period_months": 61,
            "detection_gap_fraction_pct": 0.5,
            "raw_imagery_retention_days": 91,
            "signal_source_rate_limit_per_s": 10_001,
            "unknown_value": 1,
        },
        current,
    )
    assert errors == {
        "acknowledgement_sla_hours": "1 to 720 hours",
        "warranty_period_months": "1 to 60 months",
        "signal_source_rate_limit_per_s": "1 to 10,000 payloads per second",
        "detection_gap_fraction_pct": "1% to 100%",
        "raw_imagery_retention_days": "1 to 90 days",
        "unknown_value": None,
    }
    assert current.merge_distance_m == Decimal(20)


def test_number_types_and_precision_are_checked() -> None:
    errors = _field_errors({"warranty_period_months": 12.5, "merge_distance_m": 15.125, "proximity_distance_m": True})
    assert set(errors) == {"warranty_period_months", "merge_distance_m", "proximity_distance_m"}
    values = validate_change(AuthorityConfigValues(), {"merge_distance_m": 12.5, "inspection_sample_rate_pct": 0})
    assert values.merge_distance_m == Decimal("12.50") and values.inspection_sample_rate_pct == 0


def test_risk_weights_need_every_factor_in_range_and_one_above_zero() -> None:
    zeros = {f.value: 0 for f in RiskFactor}
    assert _field_errors({"risk_weights": zeros}) == {"risk_weights": "0 to 100"}
    errors = _field_errors({"risk_weights": {**zeros, "severity": 101, "potholes": 5}})
    assert set(errors) == {"risk_weights.severity", "risk_weights.potholes"}
    partial = {"severity": 50}
    assert "risk_weights.traffic_volume" in _field_errors({"risk_weights": partial})
    weights = {**zeros, "severity": 100}
    assert validate_change(AuthorityConfigValues(), {"risk_weights": weights}).risk_weights == {
        RiskFactor(k): v for k, v in weights.items()
    }


def test_auto_verify_threshold_must_exceed_the_review_threshold() -> None:
    assert _field_errors({"review_threshold": 95}) == {"review_threshold": "1 to 89"}
    assert _field_errors({"review_threshold": 60, "auto_verify_threshold": 60}) == {
        "auto_verify_threshold": "61 to 100"
    }
    values = validate_change(AuthorityConfigValues(), {"review_threshold": 95, "auto_verify_threshold": 96})
    assert (values.review_threshold, values.auto_verify_threshold) == (95, 96)


def test_sla_change_must_leave_acknowledgement_and_low_repair_sla_set() -> None:
    assert set(_field_errors({"repair_sla_high_hours": 100})) == {"acknowledgement_sla_hours", "repair_sla_low_hours"}
    configured = validate_change(AuthorityConfigValues(), MANDATORY)
    assert set(_field_errors({"acknowledgement_sla_hours": None}, configured)) == {"acknowledgement_sla_hours"}
    # Other values may be saved before the SLAs; routing stays blocked until both are set (18.7).
    other = validate_change(AuthorityConfigValues(), {"merge_distance_m": 10})
    assert resolve(other).routing_blocked
    cleared = validate_change(validate_change(configured, {"repair_sla_high_hours": 100}), {"repair_sla_high_hours": None})
    assert resolve(cleared).repair_sla_hours(Severity.HIGH) == 168 and not resolve(cleared).routing_blocked


# --- Database-backed service ----------------------------------------------------------------------


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    db_connection.execute(
        text(
            "INSERT INTO authority (id, name, authority_type) VALUES"
            " (:cpt, 'Cape Town Transport', 'metro road agency'),"
            " (:jhb, 'Johannesburg Roads Agency', 'metro road agency')"
        ),
        {"cpt": CPT, "jhb": JHB},
    )
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def service(factory: sessionmaker[Session], clock: ManualClock) -> AuthorityConfigService:
    return AuthorityConfigService(factory, AccessControl(factory, AuditLog(clock)))


ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)


def _entries(factory: sessionmaker[Session]) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT actor, action_type, record_id, previous_value, new_value FROM audit_log"
                " WHERE record_type = 'authority_config' ORDER BY id"
            )
        ).all()


def _add_incident(factory: sessionmaker[Session], created_at: datetime, authority_id: str | None) -> Any:
    with factory.begin() as session:
        return session.execute(
            text(
                "INSERT INTO incident (location, authority_id, created_at)"
                " VALUES (ST_SetSRID(ST_MakePoint(18.42, -33.92), 4326), :a, :t) RETURNING id"
            ),
            {"a": authority_id, "t": created_at},
        ).scalar_one()


def test_save_applies_values_and_audits_previous_and_new(
    service: AuthorityConfigService, factory: sessionmaker[Session], clock: ManualClock
) -> None:
    first = service.save(ADMIN, CPT, {**MANDATORY, "merge_distance_m": 20})
    assert first.version == 1 and not first.routing.blocked
    clock.advance(timedelta(hours=1))
    second = service.save(ADMIN, CPT, {"merge_distance_m": 25.5, "review_threshold": 60, "acknowledgement_sla_hours": 24})
    assert second.version == 2
    stored = service.get(ADMIN, CPT)
    assert stored.values.merge_distance_m == Decimal("25.50") and stored.effective.review_threshold == 60
    assert stored.updated_by == "admin-1"

    created, changed = _entries(factory)
    assert (created.actor, created.action_type, created.record_id) == ("admin-1", "change", CPT)
    assert created.previous_value["values"] == {
        "acknowledgement_sla_hours": None,
        "repair_sla_low_hours": None,
        "merge_distance_m": None,
    }
    # Only changed values are recorded; the unchanged acknowledgement SLA is left out.
    assert changed.previous_value["values"] == {"merge_distance_m": 20, "review_threshold": None}
    assert changed.new_value["values"] == {"merge_distance_m": 25.5, "review_threshold": 60}
    assert changed.new_value["version"] == 2 and changed.new_value["saved_at"].startswith("2026-06-01T10:00:00")

    unchanged = service.save(ADMIN, CPT, {"merge_distance_m": 25.5})
    assert unchanged.version == 2 and len(_entries(factory)) == 2


def test_rejected_change_keeps_previous_values_and_is_recorded(
    service: AuthorityConfigService, factory: sessionmaker[Session]
) -> None:
    service.save(ADMIN, CPT, {**MANDATORY, "detection_gap_fraction_pct": 40})
    with pytest.raises(ConfigValidationError) as caught:
        service.save(ADMIN, CPT, {"detection_gap_fraction_pct": 0, "merge_distance_m": 30})
    assert [e.field for e in caught.value.errors] == ["detection_gap_fraction_pct"]
    stored = service.get(ADMIN, CPT)
    assert stored.version == 1 and stored.values.merge_distance_m is None
    assert stored.values.detection_gap_fraction_pct == Decimal(40)
    rejected = _entries(factory)[-1]
    assert rejected.action_type == AuditActionType.REJECTED_ATTEMPT.value
    assert rejected.new_value["attempted_values"] == {"detection_gap_fraction_pct": 0, "merge_distance_m": 30}
    assert rejected.new_value["errors"][0]["field"] == "detection_gap_fraction_pct"
    with pytest.raises(AuthorityNotFound):
        service.save(ADMIN, "NO-SUCH", MANDATORY)


def test_only_platform_administrators_change_configuration(service: AuthorityConfigService) -> None:
    manager: Principal = principal_for("rm-cpt", [RoleBinding(Role.ROADS_MANAGER, authority_id=CPT)], mfa=True)
    with pytest.raises(AccessDenied):
        service.save(manager, CPT, {"merge_distance_m": 10})
    with pytest.raises(AccessDenied):
        service.get(manager, CPT)
    assert service.get(ADMIN, CPT).version == 0


def test_snapshot_keeps_configuration_in_force_at_creation(
    service: AuthorityConfigService, factory: sessionmaker[Session], clock: ManualClock
) -> None:
    service.save(ADMIN, CPT, {**MANDATORY, "warranty_period_months": 6})
    before_change = clock.advance(timedelta(minutes=10))
    early = _add_incident(factory, before_change, CPT)
    clock.advance(timedelta(minutes=10))
    service.save(ADMIN, CPT, {"warranty_period_months": 24, "repair_sla_critical_hours": 48})
    late = _add_incident(factory, clock.advance(timedelta(seconds=1)), CPT)
    unrouted = _add_incident(factory, clock.now(), None)

    with factory.begin() as session:
        early_snapshot = snapshot_incident(session, early)
        late_snapshot = snapshot_incident(session, late)
        assert snapshot_incident(session, unrouted) is None
    assert (early_snapshot.version, early_snapshot.warranty_period_months) == (1, 6)
    assert early_snapshot.repair_sla_hours(Severity.CRITICAL) == 72
    assert (late_snapshot.version, late_snapshot.warranty_period_months) == (2, 24)
    assert late_snapshot.repair_sla_hours(Severity.CRITICAL) == 48

    clock.advance(timedelta(days=1))
    service.save(ADMIN, CPT, {"warranty_period_months": 36})
    with factory.begin() as session:
        assert snapshot_incident(session, early) == early_snapshot
        stored = session.execute(text("SELECT config_snapshot FROM incident WHERE id = :id"), {"id": early}).scalar_one()
        assert stored["warranty_period_months"] == 6 and stored["authority_id"] == CPT
        # A Work_Order created now takes the newest values; one created earlier keeps its own.
        assert config_in_force(session, CPT, clock.now()).warranty_period_months == 36
        never_saved = config_in_force(session, JHB, clock.now())
        assert never_saved.version == 0 and never_saved.routing_blocked


def test_authorities_missing_mandatory_slas_are_routing_blocked(
    service: AuthorityConfigService, factory: sessionmaker[Session]
) -> None:
    service.save(ADMIN, JHB, {"merge_distance_m": 10})
    blocked = {r.authority_id: [m.field for m in r.missing] for r in service.routing_blocked(ADMIN)}
    assert blocked == {
        CPT: ["acknowledgement_sla_hours", "repair_sla_low_hours"],
        JHB: ["acknowledgement_sla_hours", "repair_sla_low_hours"],
    }
    service.save(ADMIN, CPT, MANDATORY)
    with factory() as session:
        assert [r.authority_id for r in routing_blocked_authorities(session)] == [JHB]


@pytest.fixture
def client(service: AuthorityConfigService) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(create_config_router(service, current_principal=lambda: ADMIN))
    with TestClient(app) as test_client:
        yield test_client


def test_api_rejects_out_of_range_values_with_named_fields(client: TestClient) -> None:
    response = client.put(f"/authorities/{CPT}/config", json={"repair_sla_low_hours": 9_000, "warranty_period_months": 0})
    assert response.status_code == 422
    errors = {e["field"]: e["allowed_range"] for e in response.json()["detail"]["errors"]}
    assert errors == {
        "acknowledgement_sla_hours": "1 to 720 hours",
        "repair_sla_low_hours": "1 to 8,760 hours",
        "warranty_period_months": "1 to 60 months",
    }
    saved = client.put(f"/authorities/{CPT}/config", json={**MANDATORY, "inspection_sample_rate_pct": 12.5})
    assert saved.status_code == 200
    body = saved.json()
    assert body["version"] == 1 and body["routing"] == {"authority_id": CPT, "blocked": False, "missing": []}
    assert body["effective"]["inspection_sample_rate_pct"] == 12.5
    assert client.get("/config/routing-blocked").json()[0]["authority_id"] == JHB
    assert client.get("/authorities/NO-SUCH/config").status_code == 404
