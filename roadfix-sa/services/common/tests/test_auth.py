"""Unit tests for IAM enforcement (roadfix_common.auth).

Decision and token tests need no database. The rest use the shared PostGIS fixtures
(``roadfix_testing.postgis``); each test's work, including Audit_Log entries, is rolled back.
Tokens are signed with a locally generated RSA key and verified through a local JWKS.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditLog
from roadfix_common.auth import (
    AUTHORITY_SCOPED_ROLES,
    INSUFFICIENT_PERMISSION_MESSAGE,
    MFA_REQUIRED_MESSAGE,
    ROLE_PERMISSIONS,
    AccessDenied,
    AccountLocked,
    Authenticator,
    BindingResolver,
    DenialReason,
    InvalidToken,
    OidcSettings,
    OidcTokenVerifier,
    Permission,
    Principal,
    ResourceRef,
    ResourceScope,
    Role,
    RoleAdministration,
    RoleBinding,
    Scope,
    SignInOutcome,
    create_authenticator,
    create_role_admin_router,
    principal_for,
)
from roadfix_common.clock import SAST, ManualClock

ISSUER = "https://iam.roadfix.test/realms/roadfix"
AUDIENCE = "roadfix-api"
START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
CPT = "CPT-TRA"
JHB = "JHB-JRA"


# --- Local signing key and JWKS -----------------------------------------------------------------


class LocalKeys:
    """A one-key JWKS held in memory, used in place of the realm's certs endpoint."""

    def __init__(self) -> None:
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.private_key.public_key()))
        jwk.update(kid="test-key", alg="RS256", use="sig")
        self.jwks = jwt.PyJWKSet.from_dict({"keys": [jwk]})

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        return self.jwks[jwt.get_unverified_header(token)["kid"]]

    def token(self, subject: str, *, now: datetime = START, **claims: Any) -> str:
        payload = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": subject,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "typ": "Bearer",
            **claims,
        }
        return jwt.encode(payload, self.private_key, algorithm="RS256", headers={"kid": "test-key"})


@pytest.fixture(scope="module")
def keys() -> LocalKeys:
    return LocalKeys()


SETTINGS = OidcSettings(issuer=ISSUER, audience=AUDIENCE, mfa_acr_values=frozenset({"2"}))


def _principal(*bindings: RoleBinding, subject: str = "user-1") -> Principal:
    return principal_for(subject, bindings, mfa=True)


# --- Permission sets and decisions (no database) -------------------------------------------------


def test_every_role_has_a_permission_set_and_the_auditor_is_read_only() -> None:
    assert set(ROLE_PERMISSIONS) == set(Role)
    assert all(p.is_read for p in ROLE_PERMISSIONS[Role.AUDITOR])
    assert {Permission.AUDIT_LOG_READ, Permission.SPEND_READ, Permission.REPAIR_COST_READ} <= set(
        ROLE_PERMISSIONS[Role.AUDITOR]
    )
    for role in AUTHORITY_SCOPED_ROLES:
        assert set(ROLE_PERMISSIONS[role].values()) == {Scope.OWN_AUTHORITY}


def test_remote_detection_roles_hold_only_their_functions() -> None:
    assert set(ROLE_PERMISSIONS[Role.DRONE_OPERATOR]) == {
        Permission.FLIGHT_REQUEST_READ,
        Permission.FLIGHT_PLAN_SUBMIT,
        Permission.DRONE_IMAGERY_UPLOAD,
        Permission.RAW_IMAGERY_READ,
    }
    assert set(ROLE_PERMISSIONS[Role.DRONE_OPERATOR].values()) == {Scope.OWN_RECORDS}
    assert {
        Permission.DPIA_APPROVE,
        Permission.RAW_IMAGERY_ACCESS_GRANT,
        Permission.RAW_IMAGERY_ACCESS_REVOKE,
        Permission.RAW_IMAGERY_ACCESS_LOG_READ,
    } <= set(ROLE_PERMISSIONS[Role.INFORMATION_OFFICER])
    assert set(ROLE_PERMISSIONS[Role.MODEL_REVIEWER]) == {
        Permission.DETECTION_MODEL_REVIEW,
        Permission.MODEL_PERFORMANCE_READ,
    }


def test_authority_users_are_limited_to_their_own_authority() -> None:
    triage = _principal(RoleBinding(Role.TRIAGE_OFFICER, authority_id=CPT))
    assert triage.decide(Permission.INCIDENT_VERIFY, ResourceScope(authority_id=CPT))
    other = triage.decide(Permission.INCIDENT_READ, ResourceScope(authority_id=JHB))
    assert not other and other.reason is DenialReason.OUTSIDE_AUTHORITY_SCOPE
    assert not triage.decide(Permission.INCIDENT_READ, ResourceScope(authority_id=None))
    assert triage.decide(Permission.WORK_ORDER_CREATE, ResourceScope(authority_id=CPT)).reason is (
        DenialReason.OUTSIDE_ROLE_PERMISSIONS
    )
    assert triage.authority_filter(Permission.INCIDENT_READ) == frozenset({CPT})


def test_war_room_reads_every_authority_but_cannot_change_finance() -> None:
    war_room = _principal(RoleBinding(Role.WAR_ROOM_OPERATOR))
    for permission in (Permission.INCIDENT_READ, Permission.WORK_ORDER_READ, Permission.BUDGET_ALLOCATION_READ, Permission.SPEND_READ):
        assert war_room.decide(permission, ResourceScope(authority_id=JHB))
    assert war_room.authority_filter(Permission.INCIDENT_READ) is None
    assert not war_room.decide(Permission.BUDGET_ALLOCATION_RECORD, ResourceScope(authority_id=JHB))


def test_contractor_and_owner_scopes() -> None:
    mine, theirs = uuid.uuid4(), uuid.uuid4()
    contractor = _principal(RoleBinding(Role.CONTRACTOR, contractor_id=mine))
    assert contractor.decide(Permission.WORK_ORDER_UPDATE, ResourceScope(authority_id=CPT, contractor_id=mine))
    assert contractor.decide(Permission.WORK_ORDER_READ, ResourceScope(contractor_id=theirs)).reason is (
        DenialReason.OUTSIDE_CONTRACTOR_SCOPE
    )
    drone = _principal(RoleBinding(Role.DRONE_OPERATOR), subject="op-7")
    assert drone.decide(Permission.FLIGHT_REQUEST_READ, ResourceScope(owners=frozenset({"op-7", "op-9"})))
    assert not drone.decide(Permission.FLIGHT_REQUEST_READ, ResourceScope(owners=frozenset({"op-9"})))


def test_role_bindings_require_their_scope() -> None:
    with pytest.raises(ValueError):
        RoleBinding(Role.ROADS_MANAGER)
    with pytest.raises(ValueError):
        RoleBinding(Role.CONTRACTOR)
    assert not principal_for("anon", ()).requires_mfa
    assert _principal(RoleBinding(Role.MODEL_REVIEWER)).requires_mfa


# --- Token validation (no database) --------------------------------------------------------------


def test_verifier_accepts_realm_tokens_and_detects_mfa(keys: LocalKeys) -> None:
    verifier = OidcTokenVerifier(SETTINGS, keys)
    now = datetime.now(UTC)
    assert verifier.verify(keys.token("u1", now=now, amr=["pwd", "otp"])).mfa
    assert verifier.verify(keys.token("u1", now=now, acr="2")).mfa
    plain = verifier.verify(keys.token("u1", now=now, acr="1", amr=["pwd"]))
    assert plain.subject == "u1" and not plain.mfa


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "another-client"},
        {"iss": "https://evil.example/realms/roadfix"},
        {"typ": "ID"},
        {"exp": int((datetime.now(UTC) - timedelta(minutes=10)).timestamp())},
    ],
)
def test_verifier_rejects_wrong_or_expired_tokens(keys: LocalKeys, overrides: dict[str, Any]) -> None:
    token = keys.token("u1", now=datetime.now(UTC), **overrides)
    with pytest.raises(InvalidToken):
        OidcTokenVerifier(SETTINGS, keys).verify(token)


def test_verifier_rejects_unsigned_and_hmac_tokens(keys: LocalKeys) -> None:
    now = datetime.now(UTC)
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "u1", "iat": int(now.timestamp()), "exp": int(now.timestamp()) + 60}
    verifier = OidcTokenVerifier(SETTINGS, keys)
    for token in (
        jwt.encode(claims, None, algorithm="none", headers={"kid": "test-key"}),
        jwt.encode(claims, "x" * 32, algorithm="HS256", headers={"kid": "test-key"}),
    ):
        with pytest.raises(InvalidToken):
            verifier.verify(token)


def test_settings_require_https_issuer() -> None:
    with pytest.raises(ValueError):
        OidcSettings(issuer="http://iam.example/realms/roadfix", audience=AUDIENCE)
    local = OidcSettings(issuer="http://localhost:8080/realms/roadfix", audience=AUDIENCE)
    assert local.resolved_jwks_url == "http://localhost:8080/realms/roadfix/protocol/openid-connect/certs"


# --- Database-backed enforcement -----------------------------------------------------------------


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


def _add_user(factory: sessionmaker[Session], subject: str, *bindings: RoleBinding) -> uuid.UUID:
    with factory.begin() as session:
        user_id = session.execute(
            text("INSERT INTO app_user (subject) VALUES (:s) RETURNING id"), {"s": subject}
        ).scalar_one()
        for b in bindings:
            session.execute(
                text(
                    "INSERT INTO user_role_binding (user_id, role, authority_id, contractor_id)"
                    " VALUES (:u, :r, :a, :c)"
                ),
                {"u": user_id, "r": b.role.value, "a": b.authority_id, "c": b.contractor_id},
            )
    return user_id


def _entries(factory: sessionmaker[Session], record_type: str) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT actor, action_type, record_id, previous_value, new_value FROM audit_log"
                " WHERE record_type = :t ORDER BY id"
            ),
            {"t": record_type},
        ).all()


@pytest.fixture
def auth(factory: sessionmaker[Session], clock: ManualClock, keys: LocalKeys) -> Authenticator:
    return create_authenticator(SETTINGS, factory, audit=AuditLog(clock), key_source=keys)


@pytest.fixture
def client(auth: Authenticator) -> Iterator[TestClient]:
    app = FastAPI()

    @app.get("/incidents/{authority_id}/{incident_id}")
    def get_incident(
        authority_id: str,
        incident_id: str,
        principal: Principal = Depends(auth.require(Permission.INCIDENT_READ)),
    ) -> dict[str, str]:
        auth.authorize(
            principal,
            Permission.INCIDENT_READ,
            ResourceRef("incident", incident_id, ResourceScope(authority_id=authority_id)),
        )
        return {"id": incident_id, "secret": "record content"}

    @app.post("/budget-allocations")
    def record_budget(principal: Principal = Depends(auth.require(Permission.BUDGET_ALLOCATION_RECORD))) -> dict:
        return {"ok": True}

    @app.post("/reports")
    def submit_report(principal: Principal = Depends(auth.require(Permission.REPORT_SUBMIT))) -> dict[str, str]:
        return {"by": principal.subject}

    with TestClient(app) as test_client:
        yield test_client


def _bearer(keys: LocalKeys, subject: str, **claims: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {keys.token(subject, now=datetime.now(UTC), **claims)}"}


def test_requests_need_a_valid_token_and_staff_need_mfa(
    client: TestClient, factory: sessionmaker[Session], keys: LocalKeys
) -> None:
    _add_user(factory, "rm-cpt", RoleBinding(Role.ROADS_MANAGER, authority_id=CPT))
    assert client.get(f"/incidents/{CPT}/i-1").status_code == 401
    no_mfa = client.get(f"/incidents/{CPT}/i-1", headers=_bearer(keys, "rm-cpt", amr=["pwd"]))
    assert no_mfa.status_code == 401 and no_mfa.json() == {"detail": MFA_REQUIRED_MESSAGE}
    ok = client.get(f"/incidents/{CPT}/i-1", headers=_bearer(keys, "rm-cpt", acr="2"))
    assert ok.status_code == 200
    # A public reporter (no staff account) needs no MFA, and may only submit Reports.
    assert client.post("/reports", headers=_bearer(keys, "citizen-1")).json() == {"by": "citizen-1"}
    assert client.get(f"/incidents/{CPT}/i-1", headers=_bearer(keys, "citizen-1")).status_code == 403


def test_denials_return_no_content_and_are_audited(
    client: TestClient, factory: sessionmaker[Session], keys: LocalKeys
) -> None:
    _add_user(factory, "rm-cpt", RoleBinding(Role.ROADS_MANAGER, authority_id=CPT))
    _add_user(factory, "auditor-1", RoleBinding(Role.AUDITOR))
    _add_user(factory, "war-room-1", RoleBinding(Role.WAR_ROOM_OPERATOR))

    other = client.get(f"/incidents/{JHB}/i-9", headers=_bearer(keys, "rm-cpt", acr="2"))
    assert other.status_code == 403 and other.json() == {"detail": INSUFFICIENT_PERMISSION_MESSAGE}
    auditor_write = client.post("/budget-allocations", headers=_bearer(keys, "auditor-1", acr="2"))
    assert auditor_write.status_code == 403
    assert client.get(f"/incidents/{JHB}/i-9", headers=_bearer(keys, "auditor-1", acr="2")).status_code == 200
    assert client.get(f"/incidents/{JHB}/i-9", headers=_bearer(keys, "war-room-1", acr="2")).status_code == 200

    [incident_denial] = _entries(factory, "incident")
    assert incident_denial.actor == "rm-cpt" and incident_denial.record_id == "i-9"
    assert incident_denial.action_type == AuditActionType.REJECTED_ATTEMPT.value
    assert incident_denial.new_value["reason"] == DenialReason.OUTSIDE_AUTHORITY_SCOPE.value
    [endpoint_denial] = _entries(factory, "endpoint")
    assert endpoint_denial.actor == "auditor-1" and endpoint_denial.record_id == "POST /budget-allocations"
    assert endpoint_denial.new_value["attempted_permission"] == Permission.BUDGET_ALLOCATION_RECORD.value


def test_five_mfa_failures_block_sign_in_for_fifteen_minutes(
    auth: Authenticator, factory: sessionmaker[Session], clock: ManualClock, keys: LocalKeys
) -> None:
    _add_user(factory, "insp-1", RoleBinding(Role.INSPECTOR))
    guard = auth.sign_in
    for attempt in range(1, 5):
        result = guard.record_failure("insp-1")
        assert result.outcome is SignInOutcome.MFA_FAILED and result.consecutive_failures == attempt
    assert guard.record_success("insp-1").allowed  # a success resets the count
    for _ in range(4):
        guard.record_failure("insp-1")
    assert guard.locked_until("insp-1") is None
    fifth = guard.record_failure("insp-1")
    assert fifth.outcome is SignInOutcome.ACCOUNT_LOCKED
    assert fifth.locked_until == START + timedelta(minutes=15)

    [block] = _entries(factory, "account_lockout")
    assert block.record_id == "insp-1" and block.new_value["consecutive_failures"] == 5
    with pytest.raises(AccountLocked):
        auth.authenticate(keys.token("insp-1", now=datetime.now(UTC), acr="2"))
    assert not guard.record_success("insp-1").allowed

    clock.advance(timedelta(minutes=14, seconds=59))
    assert guard.locked_until("insp-1") is not None
    clock.advance(timedelta(seconds=1))
    assert guard.locked_until("insp-1") is None
    assert auth.authenticate(keys.token("insp-1", now=datetime.now(UTC), acr="2")).has_role(Role.INSPECTOR)
    assert guard.record_failure("insp-1").consecutive_failures == 1  # the count restarts after a block


def test_role_changes_are_audited_and_enforced_within_five_minutes(
    auth: Authenticator, factory: sessionmaker[Session], clock: ManualClock
) -> None:
    admin = _principal(RoleBinding(Role.PLATFORM_ADMINISTRATOR), subject="admin-1")
    user_id = _add_user(factory, "to-1")
    # This instance caches the user's bindings for the full 5 minutes; the change is made elsewhere.
    resolver = BindingResolver(factory, clock=clock, ttl=timedelta(minutes=5))
    administration = RoleAdministration(factory, auth.access)

    assert resolver.resolve("to-1").bindings == ()
    clock.advance(timedelta(seconds=10))
    stored = administration.assign(admin, user_id, RoleBinding(Role.TRIAGE_OFFICER, authority_id=CPT))
    administration.change(admin, stored.id, RoleBinding(Role.TRIAGE_OFFICER, authority_id=JHB))

    clock.advance(timedelta(minutes=4, seconds=49))
    assert resolver.resolve("to-1").bindings == ()  # still the cached state, within 5 minutes
    clock.advance(timedelta(seconds=2))
    assert resolver.resolve("to-1").bindings == (RoleBinding(Role.TRIAGE_OFFICER, authority_id=JHB),)

    created, changed = _entries(factory, "user_role_binding")
    assert created.action_type == "create" and created.new_value["authority_id"] == CPT
    assert changed.action_type == "change" and changed.actor == "admin-1"
    assert changed.previous_value["role"] == changed.new_value["role"] == Role.TRIAGE_OFFICER.value
    assert (changed.previous_value["authority_id"], changed.new_value["authority_id"]) == (CPT, JHB)

    administration.revoke(admin, stored.id)
    assert _entries(factory, "user_role_binding")[-1].action_type == "delete"

    roads_manager = _principal(RoleBinding(Role.ROADS_MANAGER, authority_id=CPT), subject="rm-1")
    with pytest.raises(AccessDenied):
        administration.assign(roads_manager, user_id, RoleBinding(Role.AUDITOR))
    assert _entries(factory, "user_account")[-1].actor == "rm-1"
    with pytest.raises(ValueError):
        BindingResolver(factory, ttl=timedelta(minutes=5, seconds=1))


def test_role_admin_api_lists_assigns_changes_and_revokes(auth: Authenticator, factory: sessionmaker[Session]) -> None:
    admin = _principal(RoleBinding(Role.PLATFORM_ADMINISTRATOR), subject="admin-1")
    user_id = _add_user(factory, "rm-1", RoleBinding(Role.AUDITOR))
    app = FastAPI()
    app.include_router(create_role_admin_router(RoleAdministration(factory, auth.access), current_principal=lambda: admin))
    client = TestClient(app)

    listed = client.get("/admin/users").json()
    assert [(u["subject"], [b["role"] for b in u["bindings"]]) for u in listed] == [("rm-1", ["auditor"])]

    missing = client.post(f"/admin/users/{user_id}/role-bindings", json={"role": "roads_manager"})
    assert missing.status_code == 422
    assert [e["field"] for e in missing.json()["detail"]["errors"]] == ["authority_id"]
    created = client.post(f"/admin/users/{user_id}/role-bindings", json={"role": "roads_manager", "authority_id": CPT})
    assert created.status_code == 201 and created.json()["authority_id"] == CPT
    binding_id = created.json()["binding_id"]
    assert client.post(f"/admin/users/{user_id}/role-bindings", json={"role": "roads_manager", "authority_id": CPT}).status_code == 409
    assert client.post(f"/admin/users/{uuid.uuid4()}/role-bindings", json={"role": "auditor"}).status_code == 404

    changed = client.put(f"/admin/role-bindings/{binding_id}", json={"role": "roads_manager", "authority_id": JHB})
    assert changed.status_code == 200 and changed.json()["authority_id"] == JHB
    assert client.delete(f"/admin/role-bindings/{binding_id}").status_code == 204
    assert client.delete(f"/admin/role-bindings/{binding_id}").status_code == 404
    assert [e.action_type for e in _entries(factory, "user_role_binding")] == ["create", "change", "delete"]

    outsider = FastAPI()
    roads_manager = _principal(RoleBinding(Role.ROADS_MANAGER, authority_id=CPT), subject="rm-2")
    outsider.include_router(
        create_role_admin_router(RoleAdministration(factory, auth.access), current_principal=lambda: roads_manager)
    )
    assert TestClient(outsider).get("/admin/users").status_code == 403
