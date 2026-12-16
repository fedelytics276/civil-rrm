"""``GET /auth/me``: the signed-in caller's own roles, for the portals (Requirement 17.1).

The portals use this view only to decide which navigation to show. It returns nothing the
caller could not already prove with their token, and every service still authorises each
request itself (``Authenticator.require`` / ``Authenticator.authorize``).
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from roadfix_common.auth.principal import Principal
from roadfix_common.domain.enums import Role


class RoleBindingView(BaseModel):
    """One role held by the caller and the Authority or Contractor it is limited to."""

    model_config = ConfigDict(frozen=True)

    role: Role
    authority_id: str | None = None
    contractor_id: UUID | None = None


class PrincipalView(BaseModel):
    """The caller as the services see them for this request."""

    model_config = ConfigDict(frozen=True)

    subject: str
    roles: list[Role]
    """Distinct roles, sorted, so the response is stable."""
    bindings: list[RoleBindingView]
    mfa: bool
    """Whether the sign-in that issued the token passed multi-factor authentication."""
    requires_mfa: bool
    """Whether any held role requires MFA (every role other than public reporter)."""


def principal_view(principal: Principal) -> PrincipalView:
    return PrincipalView(
        subject=principal.subject,
        roles=sorted(principal.roles),
        bindings=[
            RoleBindingView(role=b.role, authority_id=b.authority_id, contractor_id=b.contractor_id)
            for b in principal.bindings
        ],
        mfa=principal.mfa,
        requires_mfa=principal.requires_mfa,
    )


def create_session_router(*, current_principal: Callable[..., Principal]) -> APIRouter:
    """Router exposing ``GET /auth/me``.

    ``current_principal`` is normally :meth:`~roadfix_common.auth.Authenticator.current_principal`,
    which already refuses staff tokens without MFA and blocked accounts.
    """
    router = APIRouter(prefix="/auth", tags=["auth"])

    @router.get("/me", response_model=PrincipalView, summary="The signed-in caller's roles and Authorities")
    def me(principal: Principal = Depends(current_principal)) -> PrincipalView:
        return principal_view(principal)

    return router
