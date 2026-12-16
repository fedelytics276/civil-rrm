"""``GET /auth/me`` returns the caller's own roles for portal navigation (Requirement 17.1)."""

from __future__ import annotations

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from roadfix_common.auth import AuthenticationFailed, Principal, RoleBinding, Role, create_session_router


def _client(principal: Principal | None) -> TestClient:
    def current_principal() -> Principal:
        if principal is None:
            raise AuthenticationFailed()
        return principal

    app = FastAPI()
    app.include_router(create_session_router(current_principal=current_principal))
    return TestClient(app, raise_server_exceptions=False)


def test_me_returns_sorted_roles_bindings_and_mfa_flags() -> None:
    contractor_id = uuid.uuid4()
    principal = Principal(
        subject="user-1",
        bindings=(
            RoleBinding(Role.ROADS_MANAGER, authority_id="ec-dot"),
            RoleBinding(Role.CONTRACTOR, contractor_id=contractor_id),
            RoleBinding(Role.ROADS_MANAGER, authority_id="nmb-metro"),
        ),
        mfa=True,
    )

    response = _client(principal).get("/auth/me")

    assert response.status_code == 200
    assert response.json() == {
        "subject": "user-1",
        "roles": ["contractor", "roads_manager"],
        "bindings": [
            {"role": "roads_manager", "authority_id": "ec-dot", "contractor_id": None},
            {"role": "contractor", "authority_id": None, "contractor_id": str(contractor_id)},
            {"role": "roads_manager", "authority_id": "nmb-metro", "contractor_id": None},
        ],
        "mfa": True,
        "requires_mfa": True,
    }


def test_public_reporter_does_not_require_mfa() -> None:
    principal = Principal(subject="citizen", bindings=(RoleBinding(Role.PUBLIC_REPORTER),))

    body = _client(principal).get("/auth/me").json()

    assert body["roles"] == ["public_reporter"]
    assert body["requires_mfa"] is False
    assert body["mfa"] is False


def test_me_refuses_unauthenticated_callers() -> None:
    response = _client(None).get("/auth/me")

    assert response.status_code == 401
