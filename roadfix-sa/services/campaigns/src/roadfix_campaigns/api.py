"""Campaign_Manager endpoints (Requirements 2.1-2.4, 2.6, 2.10).

* ``POST /campaigns`` with ``{"name": ..., "start_date": "2026-07-01", "end_date": "2026-09-30",
  "scope": ["GT"], "targets": [{"geographic_unit_id": "GT", "measure": "incidents repaired",
  "value": 500}, {"geographic_unit_id": "JHB", "measure": "median repair time", "severity": "High",
  "value": 72}]}``: create a Campaign (``campaign:create``); 201 with the Campaign. 422 with
  ``errors`` naming each failing field and ``submitted`` holding the values as entered (2.4).
* ``GET /campaigns?status=`` and ``GET /campaigns/{campaign_id}``: Campaign definitions, status
  and participants (War_Room_Operators and Roads_Managers).
* ``POST /campaigns/{campaign_id}/participants/{authority_id}``: a Roads_Manager confirms
  participation of the Authority (``campaign:participation:confirm``, own Authority); 409 with
  ``reason`` and ``message`` when refused (2.10).

Outside the caller's permissions or Authority every endpoint answers 403 with the fixed message;
404 for an unknown Campaign or Authority; 503 when the Audit_Log entry cannot be written
(nothing changed). Campaign metrics are served by ``GET /campaigns/{id}/metrics`` (task 11.3).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal
from roadfix_common.domain import CampaignStatus

from roadfix_campaigns.service import (
    AuthorityNotFound,
    Campaign,
    CampaignNotFound,
    CampaignParticipant,
    CampaignRejected,
    CampaignService,
    ParticipationRejected,
)

_UNPROCESSABLE = 422


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except CampaignRejected as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE,
            detail={"errors": [e.model_dump(mode="json") for e in exc.errors], "submitted": exc.submitted},
        ) from exc
    except ParticipationRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"reason": exc.reason.value, "message": exc.message}
        ) from exc
    except (CampaignNotFound, AuthorityNotFound) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AuditWriteError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_campaign_router(service: CampaignService, *, current_principal: Callable[..., Principal]) -> APIRouter:
    """Campaign endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`."""
    router = APIRouter(tags=["campaigns"])

    @router.post(
        "/campaigns", response_model=Campaign, status_code=status.HTTP_201_CREATED, summary="Create a Campaign"
    )
    def create_campaign(payload: Any = Body(...), principal: Principal = Depends(current_principal)) -> Campaign:
        return _call(lambda: service.create_campaign(principal, payload))

    @router.get("/campaigns", response_model=list[Campaign], summary="Campaigns, latest start first")
    def campaigns(
        campaign_status: CampaignStatus | None = Query(None, alias="status"),
        principal: Principal = Depends(current_principal),
    ) -> list[Campaign]:
        return _call(lambda: service.campaigns(principal, campaign_status))

    @router.get("/campaigns/{campaign_id}", response_model=Campaign, summary="A Campaign")
    def campaign(campaign_id: UUID, principal: Principal = Depends(current_principal)) -> Campaign:
        return _call(lambda: service.campaign(principal, campaign_id))

    @router.post(
        "/campaigns/{campaign_id}/participants/{authority_id}",
        response_model=CampaignParticipant,
        summary="Confirm participation of the Roads_Manager's Authority",
    )
    def confirm_participation(
        campaign_id: UUID, authority_id: str, principal: Principal = Depends(current_principal)
    ) -> CampaignParticipant:
        return _call(lambda: service.confirm_participation(principal, campaign_id, authority_id))

    return router


__all__ = ["create_campaign_router"]
