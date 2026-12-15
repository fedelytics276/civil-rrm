"""Planning endpoints of the Risk_Engine (Requirements 9.5-9.8).

* ``GET /planning/ranked-incidents?authority_id=&limit=&offset=``: the Authority's open
  Incidents by descending Risk_Score, ties by earliest report, with "partial" and the missing
  factors (``incident:read``). ``authority_id`` defaults to the caller's Authority; 422 when
  the caller has no single Authority and names none.
* ``POST /work-packages`` with ``{"incident_ids": [...], "distance_m": ..., "authority_id": ...}``:
  create a work package (201, ``work_order:create``). 422 with ``errors`` (each failing field)
  or ``failures`` (each failing Incident and its reasons, 9.8); nothing is changed.
* ``GET /work-packages/{work_package_id}``: a work package and its members
  (``work_order:read``). 404 unknown package.

Every endpoint answers 503 when the Audit_Log entry cannot be written (nothing is changed).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal

from roadfix_risk.planning import (
    PlanningInputInvalid,
    PlanningService,
    RankedIncidentList,
    WorkPackage,
    WorkPackageInvalid,
    WorkPackageNotFound,
    WorkPackageRejected,
    WorkPackageRequest,
)

_UNPROCESSABLE = 422


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except PlanningInputInvalid as exc:
        raise HTTPException(status_code=_UNPROCESSABLE, detail={"field": exc.field, "message": exc.message}) from exc
    except WorkPackageInvalid as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE, detail={"errors": [e.model_dump(mode="json") for e in exc.errors]}
        ) from exc
    except WorkPackageRejected as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE, detail={"failures": [f.model_dump(mode="json") for f in exc.failures]}
        ) from exc
    except WorkPackageNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AuditWriteError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_planning_router(service: PlanningService, *, current_principal: Callable[..., Principal]) -> APIRouter:
    """Planning endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`."""
    router = APIRouter(tags=["planning"])

    @router.get(
        "/planning/ranked-incidents",
        response_model=RankedIncidentList,
        summary="Open Incidents of an Authority ranked by descending Risk_Score",
    )
    def ranked_incidents(
        authority_id: str | None = Query(None, max_length=100),
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        principal: Principal = Depends(current_principal),
    ) -> RankedIncidentList:
        return _call(lambda: service.ranked_incidents(principal, authority_id=authority_id, limit=limit, offset=offset))

    @router.post(
        "/work-packages",
        response_model=WorkPackage,
        status_code=status.HTTP_201_CREATED,
        summary="Create a work package of 2 to 200 open Incidents within a distance of each other",
    )
    def create_work_package(request: WorkPackageRequest, principal: Principal = Depends(current_principal)) -> WorkPackage:
        return _call(
            lambda: service.create_work_package(
                principal, request.incident_ids, request.distance_m, authority_id=request.authority_id
            )
        )

    @router.get("/work-packages/{work_package_id}", response_model=WorkPackage, summary="A work package")
    def work_package(work_package_id: UUID, principal: Principal = Depends(current_principal)) -> WorkPackage:
        return _call(lambda: service.work_package(principal, work_package_id))

    return router


__all__ = ["create_planning_router"]
