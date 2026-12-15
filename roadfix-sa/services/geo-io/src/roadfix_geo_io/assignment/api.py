"""War_Room endpoints for unlocated Incidents (Requirements 1.5, 1.6, 1.7).

* ``PUT /incidents/{incident_id}/geography``: assign an unlocated Incident to a Metro or Local
  Municipality and one of its Settlement_Areas; the Province is taken from the Municipality.
  404 for an unknown Incident, 409 if it is not flagged unlocated, 422 for an invalid choice,
  503 if the Audit_Log entry cannot be written (nothing is changed).
* ``GET /triage/unlocated``: the unlocated Incidents in the War_Room triage queue, oldest
  first, with the total unlocated count.

Both need ``incident:geography:assign`` (War_Room_Operator).
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal
from roadfix_geo_io.assignment.service import (
    GeographicAssignmentService,
    IncidentGeography,
    IncidentNotFound,
    IncidentNotUnlocated,
    ManualAssignmentRejected,
    ManualAssignmentRequest,
    UnlocatedQueue,
)

_UNPROCESSABLE = 422


def create_assignment_router(
    service: GeographicAssignmentService,
    *,
    current_principal: Callable[..., Principal],
) -> APIRouter:
    router = APIRouter(tags=["geographic assignment"])

    @router.put(
        "/incidents/{incident_id}/geography",
        response_model=IncidentGeography,
        summary="Assign an unlocated Incident to a Municipality and Settlement_Area",
    )
    def assign_geography(
        incident_id: UUID,
        body: ManualAssignmentRequest,
        principal: Principal = Depends(current_principal),
    ) -> IncidentGeography:
        try:
            return service.assign_manually(principal, incident_id, body)
        except IncidentNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except IncidentNotUnlocated as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except ManualAssignmentRejected as exc:
            raise HTTPException(
                status_code=_UNPROCESSABLE, detail={"field": exc.field, "message": exc.message}
            ) from exc
        except AuditWriteError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    @router.get(
        "/triage/unlocated",
        response_model=UnlocatedQueue,
        summary="Unlocated Incidents in the War_Room triage queue",
    )
    def unlocated_queue(
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        principal: Principal = Depends(current_principal),
    ) -> UnlocatedQueue:
        return service.unlocated_queue(principal, limit=limit, offset=offset)

    return router
