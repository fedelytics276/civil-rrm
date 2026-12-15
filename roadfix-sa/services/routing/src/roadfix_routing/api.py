"""War_Room and report endpoints of the Routing_Engine (Requirements 6.5, 6.11).

* ``PUT /incidents/{incident_id}/authority`` with ``{"authority_id": ...}``: assign an
  Incident from the routing part of the War_Room triage queue. 404 unknown Incident, 409 not
  in the routing triage queue, 422 unknown or routing-blocked Authority, 503 when the
  Audit_Log entry cannot be written (nothing is changed). Needs ``incident:authority:assign``.
* ``GET /triage/routing``: ambiguous ownership, no road match and routing blocked Incidents,
  oldest first, with counts per reason; ``reason`` filters. Needs ``incident:authority:assign``.
* ``GET /routing/auto-assignment-rate?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD``: the rate
  nationally and per Authority. Needs ``authority_dashboard:read``.

Ownership disputes (:func:`create_dispute_router`, Requirements 6.6-6.9):

* ``POST /incidents/{incident_id}/ownership-disputes`` with ``{"proposed_authority_id": ...,
  "reason": ...}``: raise a dispute (201). 422 lists each failing condition (6.7), 404 unknown
  Incident, 409 Incident not open or not assigned. Needs ``incident:ownership:dispute`` for
  the assigned Authority.
* ``GET /triage/ownership-disputes``: open disputes, oldest first. Needs
  ``incident:ownership:resolve``.
* ``POST /ownership-disputes/{dispute_id}/resolution`` with ``{"resolution": "reassigned" |
  "confirmed", "authority_id": ...}``: resolve a dispute. 404 unknown dispute, 409 already
  resolved, Incident changed meanwhile or Road_Ownership_Map change refused, 422 unusable
  Authority. Needs ``incident:ownership:resolve``.

Every endpoint answers 503 when the Audit_Log entry cannot be written (nothing is changed).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal
from roadfix_common.domain import TriageReason
from roadfix_geo_io.ownership import OwnershipChangeRejected
from roadfix_routing.disputes import (
    DisputeAlreadyResolved,
    DisputeQueue,
    DisputeRejected,
    DisputeResolutionRequest,
    DisputeResolutionResult,
    DisputeService,
    IncidentNotDisputable,
    OwnershipDispute,
    OwnershipDisputeNotFound,
    OwnershipDisputeRequest,
)
from roadfix_routing.service import (
    AuthorityAssignment,
    AutoAssignmentRateReport,
    IncidentNotFound,
    IncidentNotInRoutingQueue,
    RoutingInputInvalid,
    RoutingService,
    RoutingTriageQueue,
    WarRoomAssignmentRequest,
)

_UNPROCESSABLE = 422


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except RoutingInputInvalid as exc:
        raise HTTPException(status_code=_UNPROCESSABLE, detail={"field": exc.field, "message": exc.message}) from exc
    except DisputeRejected as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE, detail={"violations": [v.model_dump(mode="json") for v in exc.violations]}
        ) from exc
    except (IncidentNotFound, OwnershipDisputeNotFound) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (IncidentNotInRoutingQueue, IncidentNotDisputable, DisputeAlreadyResolved, OwnershipChangeRejected) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuditWriteError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_routing_router(service: RoutingService, *, current_principal: Callable[..., Principal]) -> APIRouter:
    """Routing endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`."""
    router = APIRouter(tags=["routing"])

    @router.put(
        "/incidents/{incident_id}/authority",
        response_model=AuthorityAssignment,
        summary="Assign an Incident from the War_Room triage queue to an Authority",
    )
    def assign_authority(
        incident_id: UUID, body: WarRoomAssignmentRequest, principal: Principal = Depends(current_principal)
    ) -> AuthorityAssignment:
        return _call(lambda: service.assign_from_triage(principal, incident_id, body))

    @router.get(
        "/triage/routing",
        response_model=RoutingTriageQueue,
        summary="Ambiguous ownership, no road match and routing blocked Incidents",
    )
    def routing_queue(
        reason: TriageReason | None = Query(None),
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        principal: Principal = Depends(current_principal),
    ) -> RoutingTriageQueue:
        return _call(lambda: service.triage_queue(principal, reason=reason, limit=limit, offset=offset))

    @router.get(
        "/routing/auto-assignment-rate",
        response_model=AutoAssignmentRateReport,
        summary="Auto-assignment rate per Authority and nationally for a verification date range",
    )
    def auto_assignment_rate(
        date_from: date = Query(...),
        date_to: date = Query(...),
        principal: Principal = Depends(current_principal),
    ) -> AutoAssignmentRateReport:
        return _call(lambda: service.auto_assignment_rate(principal, date_from, date_to))

    return router


def create_dispute_router(service: DisputeService, *, current_principal: Callable[..., Principal]) -> APIRouter:
    """Ownership dispute endpoints. ``current_principal`` returns the :class:`Principal`."""
    router = APIRouter(tags=["ownership disputes"])

    @router.post(
        "/incidents/{incident_id}/ownership-disputes",
        response_model=OwnershipDispute,
        status_code=status.HTTP_201_CREATED,
        summary="Dispute the owning Authority of an Incident",
    )
    def create_dispute(
        incident_id: UUID, body: OwnershipDisputeRequest, principal: Principal = Depends(current_principal)
    ) -> OwnershipDispute:
        return _call(lambda: service.create_dispute(principal, incident_id, body))

    @router.get(
        "/triage/ownership-disputes",
        response_model=DisputeQueue,
        summary="Open ownership disputes, oldest first",
    )
    def dispute_queue(
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        principal: Principal = Depends(current_principal),
    ) -> DisputeQueue:
        return _call(lambda: service.open_disputes(principal, limit=limit, offset=offset))

    @router.post(
        "/ownership-disputes/{dispute_id}/resolution",
        response_model=DisputeResolutionResult,
        summary="Resolve an ownership dispute by reassigning the Incident or confirming its Authority",
    )
    def resolve_dispute(
        dispute_id: UUID, body: DisputeResolutionRequest, principal: Principal = Depends(current_principal)
    ) -> DisputeResolutionResult:
        return _call(lambda: service.resolve_dispute(principal, dispute_id, body))

    return router


__all__ = ["create_dispute_router", "create_routing_router"]
