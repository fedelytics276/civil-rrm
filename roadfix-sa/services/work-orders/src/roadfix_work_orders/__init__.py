"""Work_Order_Service (Requirements 10.1-10.11, 24.11, 26.10).

* :mod:`~roadfix_work_orders.service`: Work_Order creation for Incidents or a work package,
  assignment to an in-house team or accredited Contractor, eligibility checks, and the lookup
  used by closing, QA and Finance.
* :mod:`~roadfix_work_orders.close`: Field_App repair records and Repair_Evidence, Work_Order
  closure (evidence and cost checks, Incidents ``repaired``, cold-mix follow-up Incidents, the
  Work_Order-closed event) and planned lane or road closures.
* :mod:`~roadfix_work_orders.api`: the ``/work-orders`` endpoints.

The database side is Alembic revisions ``0012`` (``work_order``, ``work_order_line``, the
``incident.auto_verified_awaiting_confirmation`` mark) and ``0013`` (``repair_record``,
``repair_evidence_photo``, ``work_order_line.repair_cost``,
``incident.follow_up_of_incident_id``, ``planned_closure``) in ``db/migrations``.
"""

from roadfix_work_orders.close import (
    ClosedLine,
    ClosedWorkOrder,
    CloseFailure,
    CloseItem,
    CloseProblem,
    CloseReason,
    CloseRequest,
    IncidentNotOnWorkOrder,
    PlannedClosure,
    PlannedClosureIn,
    PlannedClosureRejected,
    RepairCostIn,
    RepairRecord,
    RepairRecordRejected,
    WorkOrderCloseRejected,
    WorkOrderClosingService,
    WorkOrderNotFound,
    WorkOrderNotOpen,
    load_repair_records,
)
from roadfix_work_orders.service import (
    AWAITING_CONFIRMATION_MESSAGE,
    MAX_WORK_ORDER_INCIDENTS,
    MIN_WORK_ORDER_INCIDENTS,
    WORK_ORDER_RECORD_TYPE,
    WorkOrder,
    WorkOrderError,
    WorkOrderErrorCode,
    WorkOrderFailure,
    WorkOrderFailureReason,
    WorkOrderFieldError,
    WorkOrderInputInvalid,
    WorkOrderInvalid,
    WorkOrderRejected,
    WorkOrderRequest,
    WorkOrderService,
    load_work_order,
)

__all__ = [
    "AWAITING_CONFIRMATION_MESSAGE",
    "MAX_WORK_ORDER_INCIDENTS",
    "MIN_WORK_ORDER_INCIDENTS",
    "WORK_ORDER_RECORD_TYPE",
    "CloseFailure",
    "CloseItem",
    "CloseProblem",
    "CloseReason",
    "CloseRequest",
    "ClosedLine",
    "ClosedWorkOrder",
    "IncidentNotOnWorkOrder",
    "PlannedClosure",
    "PlannedClosureIn",
    "PlannedClosureRejected",
    "RepairCostIn",
    "RepairRecord",
    "RepairRecordRejected",
    "WorkOrder",
    "WorkOrderCloseRejected",
    "WorkOrderClosingService",
    "WorkOrderError",
    "WorkOrderErrorCode",
    "WorkOrderFailure",
    "WorkOrderFailureReason",
    "WorkOrderFieldError",
    "WorkOrderInputInvalid",
    "WorkOrderInvalid",
    "WorkOrderNotFound",
    "WorkOrderNotOpen",
    "WorkOrderRejected",
    "WorkOrderRequest",
    "WorkOrderService",
    "load_repair_records",
    "load_work_order",
]
