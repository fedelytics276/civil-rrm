"""Escalation_Service endpoints (Requirements 8.2-8.5).

* ``POST /incidents/{incident_id}/acknowledgement``: a Triage_Officer or Roads_Manager of the
  assigned Authority acknowledges the Incident's current assignment (``incident:acknowledge``).
  Repeating it returns the stored acknowledgement. 404 unknown Incident, 409 not assigned or
  scheduled.
* ``GET /incidents/{incident_id}/escalation``: acknowledgement, escalation tier and SLA_Breach
  of the Incident (``incident:read``). 404 unknown Incident.
* ``GET /escalations/war-room``: the War_Room escalation queue (``escalation:read``).

Every endpoint answers 503 when the Audit_Log entry cannot be written (nothing is changed).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal
from roadfix_escalation.service import (
    Acknowledgement,
    EscalationService,
    IncidentEscalationStatus,
    IncidentNotAcknowledgeable,
    IncidentNotFound,
    WarRoomEscalationQueue,
)


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except IncidentNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IncidentNotAcknowledgeable as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuditWriteError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_escalation_router(service: EscalationService, *, current_principal: Callable[..., Principal]) -> APIRouter:
    """Escalation endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`."""
    router = APIRouter(tags=["escalation"])

    @router.post(
        "/incidents/{incident_id}/acknowledgement",
        response_model=Acknowledgement,
        summary="Acknowledge an Incident assigned to your Authority",
    )
    def acknowledge(incident_id: UUID, principal: Principal = Depends(current_principal)) -> Acknowledgement:
        return _call(lambda: service.acknowledge(principal, incident_id))

    @router.get(
        "/incidents/{incident_id}/escalation",
        response_model=IncidentEscalationStatus,
        summary="Acknowledgement, escalation tier and SLA_Breach of an Incident",
    )
    def incident_escalation(
        incident_id: UUID, principal: Principal = Depends(current_principal)
    ) -> IncidentEscalationStatus:
        return _call(lambda: service.incident_status(principal, incident_id))

    @router.get(
        "/escalations/war-room",
        response_model=WarRoomEscalationQueue,
        summary="Unacknowledged Incidents escalated to the War_Room, oldest escalation first",
    )
    def war_room_queue(
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        principal: Principal = Depends(current_principal),
    ) -> WarRoomEscalationQueue:
        return _call(lambda: service.war_room_queue(principal, limit=limit, offset=offset))

    return router


__all__ = ["create_escalation_router"]
