"""QA_Service endpoints (Requirements 11.3-11.6, 11.8).

* ``POST /inspections/{incident_id}/result`` with ``{"result": "pass"}`` or ``{"result": "fail",
  "failure_reason": ..., "photos": [...]}``: record the Inspector's result of the Incident's
  pending inspection (``inspection:record``). 422 with ``errors`` naming each failing field
  (a failure without a reason or without an in-app photo); 403 with the independence message
  when the Inspector belongs to the Contractor or in-house team that did the repair (11.5);
  404 when the Incident has no inspection; 409 when the result is already recorded.
* ``GET /inspections/pending``: inspections waiting for a result (``inspection:record``).
* ``GET /authorities/{authority_id}/inspections/overdue``: the Authority's "inspection overdue"
  Incidents for the Authority_Dashboard (``authority_dashboard:read``).
* ``GET /warranty/failure-rates?start=&end=&group_by=&authority_id=&contractor_id=``: the
  warranty failure rate per Authority, Contractor or Geographic_Unit (11.8).

Outside the caller's permissions or Authority every endpoint answers 403 with the fixed message;
503 when the Audit_Log entry cannot be written (nothing is changed).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal

from roadfix_qa.service import (
    Inspection,
    InspectionAlreadyRecorded,
    InspectionNotFound,
    InspectionOutcome,
    InspectionResultRejected,
    InspectorNotIndependent,
    QAService,
)
from roadfix_qa.warranty import FailureRateGrouping, FailureRateReport, WarrantyService

_UNPROCESSABLE = 422


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except InspectionResultRejected as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE, detail={"errors": [e.model_dump(mode="json") for e in exc.errors]}
        ) from exc
    except InspectorNotIndependent as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except InspectionNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InspectionAlreadyRecorded as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=_UNPROCESSABLE, detail=str(exc)) from exc
    except AuditWriteError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_qa_router(
    service: QAService, warranty: WarrantyService, *, current_principal: Callable[..., Principal]
) -> APIRouter:
    """QA endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`."""
    router = APIRouter(tags=["quality assurance"])

    @router.post(
        "/inspections/{incident_id}/result",
        response_model=InspectionOutcome,
        summary="Record the pass or fail of an Incident's pending inspection",
    )
    def record_inspection(
        incident_id: UUID, payload: Any = Body(...), principal: Principal = Depends(current_principal)
    ) -> InspectionOutcome:
        return _call(lambda: service.record_inspection(principal, incident_id, payload))

    @router.get("/inspections/pending", response_model=list[Inspection], summary="Inspections waiting for a result")
    def pending_inspections(
        authority_id: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        principal: Principal = Depends(current_principal),
    ) -> list[Inspection]:
        return _call(lambda: service.pending_inspections(principal, authority_id=authority_id, limit=limit))

    @router.get(
        "/authorities/{authority_id}/inspections/overdue",
        response_model=list[Inspection],
        summary='The Authority\'s "inspection overdue" Incidents',
    )
    def overdue_inspections(authority_id: str, principal: Principal = Depends(current_principal)) -> list[Inspection]:
        return _call(lambda: service.overdue_inspections(principal, authority_id))

    @router.get("/warranty/failure-rates", response_model=FailureRateReport, summary="Warranty failure rates")
    def failure_rates(
        start: date,
        end: date,
        group_by: FailureRateGrouping = FailureRateGrouping.AUTHORITY,
        authority_id: str | None = None,
        contractor_id: UUID | None = None,
        principal: Principal = Depends(current_principal),
    ) -> FailureRateReport:
        return _call(
            lambda: warranty.failure_rates(
                principal, start=start, end=end, group_by=group_by, authority_id=authority_id, contractor_id=contractor_id
            )
        )

    return router


__all__ = ["create_qa_router"]
