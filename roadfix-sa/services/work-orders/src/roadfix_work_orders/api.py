"""Work_Order endpoints of the Work_Order_Service (Requirements 10.1-10.11, 24.11, 26.10).

* ``POST /work-orders`` with ``{"incident_ids": [...]}`` or ``{"work_package_id": ...}``, plus
  ``"contractor_id"`` (the in-house team or Contractor) and optionally ``"authority_id"``:
  create an open Work_Order and set its Incidents ``scheduled`` (201, ``work_order:create``
  and ``work_order:assign`` for the Authority). 422 with ``errors`` (each failing field:
  selection, count, repeated Incidents, assignee, accreditation, work package) and
  ``failures`` (each ineligible Incident with all its reasons); nothing is changed. 422 with
  ``field`` when the caller has no single Authority and names none. 403 outside the caller's
  permissions or Authority.

With a :class:`~roadfix_work_orders.close.WorkOrderClosingService`:

* ``PUT /work-orders/{id}/incidents/{incident_id}/repair-record``: the Field_App repair record
  of one Incident (``repair_evidence:submit``); returns the stored record with the evidence
  problems a close would report. 422 with ``errors`` (each failing field, including a repair
  method that is not approved); the stored record is unchanged.
* ``GET /work-orders/{id}/repair-records``: the stored records (``work_order:read``).
* ``POST /work-orders/{id}/close`` with ``{"repair_costs": [{"incident_id", "repair_cost"}]}``:
  close the Work_Order and set its Incidents ``repaired`` (``work_order:update``). 422 with
  ``errors`` (request fields) and ``failures`` (each failing Incident with each failing
  evidence item or cost); the Work_Order stays open.
* ``POST /work-orders/{id}/planned-closures`` with ``road_segment_id``, ``starts_at`` and
  ``ends_at``: record a planned closure (201, ``work_order:update``). 422 with ``errors``
  naming each failing field.

These answer 404 for an unknown Work_Order (or an Incident not on it), 409 for a closed
Work_Order and 403 outside the caller's permissions, Authority or Contractor. Every endpoint
answers 503 when the Audit_Log entry cannot be written (nothing is changed).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, status
from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal

from roadfix_work_orders.close import (
    ClosedWorkOrder,
    CloseRequest,
    IncidentNotOnWorkOrder,
    PlannedClosure,
    PlannedClosureIn,
    PlannedClosureRejected,
    RepairRecord,
    RepairRecordRejected,
    WorkOrderCloseRejected,
    WorkOrderClosingService,
    WorkOrderNotFound,
    WorkOrderNotOpen,
)
from roadfix_work_orders.service import (
    WorkOrder,
    WorkOrderInputInvalid,
    WorkOrderInvalid,
    WorkOrderRejected,
    WorkOrderRequest,
    WorkOrderService,
)

_UNPROCESSABLE = 422


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except WorkOrderInputInvalid as exc:
        raise HTTPException(status_code=_UNPROCESSABLE, detail={"field": exc.field, "message": exc.message}) from exc
    except WorkOrderInvalid as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE,
            detail={"errors": [e.model_dump(mode="json") for e in exc.errors], "failures": []},
        ) from exc
    except (WorkOrderRejected, WorkOrderCloseRejected) as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE,
            detail={
                "errors": [e.model_dump(mode="json") for e in exc.errors],
                "failures": [f.model_dump(mode="json") for f in exc.failures],
            },
        ) from exc
    except (RepairRecordRejected, PlannedClosureRejected) as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE, detail={"errors": [e.model_dump(mode="json") for e in exc.errors]}
        ) from exc
    except (WorkOrderNotFound, IncidentNotOnWorkOrder) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except WorkOrderNotOpen as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuditWriteError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_work_order_router(
    service: WorkOrderService,
    *,
    current_principal: Callable[..., Principal],
    closing: WorkOrderClosingService | None = None,
) -> APIRouter:
    """Work_Order endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`.

    The repair record, close and planned closure endpoints are added when ``closing`` is given.
    """
    router = APIRouter(tags=["work orders"])

    @router.post(
        "/work-orders",
        response_model=WorkOrder,
        status_code=status.HTTP_201_CREATED,
        summary="Create a Work_Order for 1 to 100 Incidents or a work package and assign it",
    )
    def create_work_order(request: WorkOrderRequest, principal: Principal = Depends(current_principal)) -> WorkOrder:
        return _call(lambda: service.create_work_order(principal, request))

    if closing is None:
        return router

    @router.put(
        "/work-orders/{work_order_id}/incidents/{incident_id}/repair-record",
        response_model=RepairRecord,
        summary="Synchronise the Field_App repair record and Repair_Evidence of one Incident",
    )
    def record_repair(
        work_order_id: UUID,
        incident_id: UUID,
        payload: Any = Body(...),
        principal: Principal = Depends(current_principal),
    ) -> RepairRecord:
        return _call(lambda: closing.record_repair(principal, work_order_id, incident_id, payload))

    @router.get(
        "/work-orders/{work_order_id}/repair-records",
        response_model=list[RepairRecord],
        summary="The repair records stored for a Work_Order",
    )
    def repair_records(work_order_id: UUID, principal: Principal = Depends(current_principal)) -> list[RepairRecord]:
        return _call(lambda: closing.repair_records(principal, work_order_id))

    @router.post(
        "/work-orders/{work_order_id}/close",
        response_model=ClosedWorkOrder,
        summary="Close a Work_Order with Repair_Evidence and a repair cost per Incident",
    )
    def close_work_order(
        work_order_id: UUID, request: CloseRequest, principal: Principal = Depends(current_principal)
    ) -> ClosedWorkOrder:
        return _call(lambda: closing.close_work_order(principal, work_order_id, request))

    @router.post(
        "/work-orders/{work_order_id}/planned-closures",
        response_model=PlannedClosure,
        status_code=status.HTTP_201_CREATED,
        summary="Record a planned lane or road closure on a Work_Order",
    )
    def record_planned_closure(
        work_order_id: UUID, request: PlannedClosureIn, principal: Principal = Depends(current_principal)
    ) -> PlannedClosure:
        return _call(lambda: closing.record_planned_closure(principal, work_order_id, request))

    return router


__all__ = ["create_work_order_router"]
