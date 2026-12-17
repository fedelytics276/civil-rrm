"""Platform_Administrator user and role endpoints (Requirements 17.1, 17.9).

* ``GET /admin/users``: every user account with its role bindings (``user_account:read``).
* ``POST /admin/users/{user_id}/role-bindings`` with ``{"role": ..., "authority_id": ...,
  "contractor_id": ...}``: assign a role (201 with the stored binding).
* ``PUT /admin/role-bindings/{binding_id}``: change the role, Authority or Contractor of a binding.
* ``DELETE /admin/role-bindings/{binding_id}``: revoke a binding (204).

Changes need ``role_binding:manage`` and are written with an Audit_Log entry holding the previous
and new role and Authority (:class:`~roadfix_common.auth.admin.RoleAdministration`); they apply to
every request made more than 5 minutes later. A binding that misses its Authority (Triage_Officer,
Roads_Manager) or Contractor is refused with 422 ``{"errors": [{"field", "message"}]}``; 404 for
an unknown user or binding; 409 when the binding duplicates another or names an unknown Authority
or Contractor; 403 outside the caller's permissions; 503 when the Audit_Log entry cannot be
written (nothing changed).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field

from roadfix_common.audit import AuditWriteError
from roadfix_common.auth.admin import (
    RoleAdministration,
    RoleBindingConflict,
    RoleBindingNotFound,
    StoredRoleBinding,
    UserAccount,
)
from roadfix_common.auth.permissions import AUTHORITY_SCOPED_ROLES
from roadfix_common.auth.principal import Principal, RoleBinding
from roadfix_common.domain.enums import Role

_UNPROCESSABLE = 422


class RoleBindingRequest(BaseModel):
    """A role, with the Authority (Triage_Officer, Roads_Manager) or Contractor it is limited to."""

    model_config = ConfigDict(extra="forbid")

    role: Role
    authority_id: str | None = Field(None, min_length=1, max_length=100)
    contractor_id: UUID | None = None


class StoredRoleBindingView(BaseModel):
    binding_id: UUID
    user_id: UUID
    role: Role
    authority_id: str | None
    contractor_id: UUID | None

    @classmethod
    def of(cls, stored: StoredRoleBinding) -> StoredRoleBindingView:
        return cls(
            binding_id=stored.id,
            user_id=stored.user_id,
            role=stored.binding.role,
            authority_id=stored.binding.authority_id,
            contractor_id=stored.binding.contractor_id,
        )


class UserAccountView(BaseModel):
    user_id: UUID
    subject: str
    display_name: str | None
    is_active: bool
    bindings: list[StoredRoleBindingView]

    @classmethod
    def of(cls, user: UserAccount) -> UserAccountView:
        return cls(
            user_id=user.id,
            subject=user.subject,
            display_name=user.display_name,
            is_active=user.is_active,
            bindings=[StoredRoleBindingView.of(b) for b in user.bindings],
        )


def role_binding_of(request: RoleBindingRequest) -> RoleBinding:
    """The :class:`RoleBinding` of a request, or HTTP 422 naming each failing field."""
    errors: list[dict[str, str]] = []
    if request.role in AUTHORITY_SCOPED_ROLES and request.authority_id is None:
        errors.append({"field": "authority_id", "message": f"A {request.role.value} role must name an Authority"})
    if request.role is Role.CONTRACTOR and request.contractor_id is None:
        errors.append({"field": "contractor_id", "message": "A contractor role must name a Contractor"})
    if request.role is not Role.CONTRACTOR and request.contractor_id is not None:
        errors.append({"field": "contractor_id", "message": "Only a contractor role names a Contractor"})
    if errors:
        raise HTTPException(status_code=_UNPROCESSABLE, detail={"errors": errors})
    return RoleBinding(request.role, authority_id=request.authority_id, contractor_id=request.contractor_id)


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except RoleBindingNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RoleBindingConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuditWriteError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_role_admin_router(
    administration: RoleAdministration, *, current_principal: Callable[..., Principal]
) -> APIRouter:
    """User and role-binding endpoints for the Platform_Administrator portal pages."""
    router = APIRouter(prefix="/admin", tags=["users and roles"])

    @router.get("/users", response_model=list[UserAccountView], summary="User accounts and their roles")
    def users(principal: Principal = Depends(current_principal)) -> list[UserAccountView]:
        return [UserAccountView.of(u) for u in _call(lambda: administration.users(principal))]

    @router.post(
        "/users/{user_id}/role-bindings",
        response_model=StoredRoleBindingView,
        status_code=status.HTTP_201_CREATED,
        summary="Assign a role to a user",
    )
    def assign(
        user_id: UUID, body: RoleBindingRequest, principal: Principal = Depends(current_principal)
    ) -> StoredRoleBindingView:
        binding = role_binding_of(body)
        return StoredRoleBindingView.of(_call(lambda: administration.assign(principal, user_id, binding)))

    @router.put(
        "/role-bindings/{binding_id}", response_model=StoredRoleBindingView, summary="Change a role binding"
    )
    def change(
        binding_id: UUID, body: RoleBindingRequest, principal: Principal = Depends(current_principal)
    ) -> StoredRoleBindingView:
        binding = role_binding_of(body)
        return StoredRoleBindingView.of(_call(lambda: administration.change(principal, binding_id, binding)))

    @router.delete(
        "/role-bindings/{binding_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Revoke a role binding"
    )
    def revoke(binding_id: UUID, principal: Principal = Depends(current_principal)) -> Response:
        _call(lambda: administration.revoke(principal, binding_id))
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return router


__all__ = [
    "RoleBindingRequest",
    "StoredRoleBindingView",
    "UserAccountView",
    "create_role_admin_router",
    "role_binding_of",
]
