"""Platform_Administrator configuration endpoints (Requirement 18.1).

* ``GET /authorities/{authority_id}/config``: configured values, the values that apply
  (Platform defaults filled in) and whether routing is blocked with the missing values.
* ``PUT /authorities/{authority_id}/config``: save a change. The body is a JSON object of
  value names to new values; ``null`` clears a value so the Platform default applies, and
  values left out are unchanged. A failing change returns 422 with every failing value and its
  allowed range, and no value is changed (18.3).
* ``GET /config/routing-blocked``: Authorities routing is blocked for, with the missing values (18.7).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, status
from pydantic import BaseModel

from roadfix_common.auth.principal import Principal
from roadfix_common.config.service import (
    CONFIG_REJECTED_MESSAGE,
    AuthorityConfigService,
    AuthorityNotFound,
    RoutingStatus,
    StoredConfig,
)
from roadfix_common.config.values import AuthorityConfigValues, ConfigValidationError, EffectiveConfig


class MissingValueOut(BaseModel):
    field: str
    label: str
    allowed_range: str


class RoutingStatusOut(BaseModel):
    authority_id: str
    blocked: bool
    missing: list[MissingValueOut]

    @classmethod
    def of(cls, routing: RoutingStatus) -> RoutingStatusOut:
        return cls(
            authority_id=routing.authority_id,
            blocked=routing.blocked,
            missing=[MissingValueOut(field=m.field, label=m.label, allowed_range=m.allowed_range) for m in routing.missing],
        )


class AuthorityConfigOut(BaseModel):
    authority_id: str
    version: int
    configured: AuthorityConfigValues
    effective: EffectiveConfig
    routing: RoutingStatusOut
    updated_at: datetime | None
    updated_by: str | None

    @classmethod
    def of(cls, stored: StoredConfig) -> AuthorityConfigOut:
        return cls(
            authority_id=stored.authority_id,
            version=stored.version,
            configured=stored.values,
            effective=stored.effective,
            routing=RoutingStatusOut.of(stored.routing),
            updated_at=stored.updated_at,
            updated_by=stored.updated_by,
        )


def create_config_router(
    service: AuthorityConfigService,
    *,
    current_principal: Callable[..., Principal],
) -> APIRouter:
    """Router for the configuration endpoints.

    ``current_principal`` is the authentication dependency (normally
    :meth:`~roadfix_common.auth.Authenticator.current_principal`); the service authorises
    each call with ``config:read``, ``config:manage`` and, for SLA values, ``sla:manage``.
    """
    router = APIRouter(tags=["configuration"])

    def _not_found(exc: AuthorityNotFound) -> HTTPException:
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    @router.get("/authorities/{authority_id}/config", response_model=AuthorityConfigOut)
    def get_config(authority_id: str, principal: Principal = Depends(current_principal)) -> AuthorityConfigOut:
        try:
            return AuthorityConfigOut.of(service.get(principal, authority_id))
        except AuthorityNotFound as exc:
            raise _not_found(exc) from exc

    @router.put("/authorities/{authority_id}/config", response_model=AuthorityConfigOut)
    def save_config(
        authority_id: str,
        change: dict[str, Any] = Body(..., description="Value names to new values; null clears a value"),
        principal: Principal = Depends(current_principal),
    ) -> AuthorityConfigOut:
        try:
            return AuthorityConfigOut.of(service.save(principal, authority_id, change))
        except AuthorityNotFound as exc:
            raise _not_found(exc) from exc
        except ConfigValidationError as exc:
            raise HTTPException(
                status_code=422,  # Unprocessable Content; the starlette constant name varies by version
                detail={"message": CONFIG_REJECTED_MESSAGE, "errors": [e.as_dict() for e in exc.errors]},
            ) from exc

    @router.get("/config/routing-blocked", response_model=list[RoutingStatusOut])
    def routing_blocked(principal: Principal = Depends(current_principal)) -> list[RoutingStatusOut]:
        return [RoutingStatusOut.of(r) for r in service.routing_blocked(principal)]

    return router
