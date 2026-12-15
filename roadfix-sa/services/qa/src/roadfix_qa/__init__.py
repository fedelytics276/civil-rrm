"""QA_Service (Requirements 11.1-11.8, 23.4).

* :mod:`~roadfix_qa.rules`: pure inspection selection (per-repair Bernoulli draws at the sample
  rate), Warranty_Period dates, the 10-working-day overdue deadline and the failure rate.
* :mod:`~roadfix_qa.service`: processing of closed Work_Orders (inspections selected, the other
  repairs closed with a Warranty_Period), inspection results with the independence check, the
  reopening of failed repairs for rework at R0, and the inspection-overdue sweep.
* :mod:`~roadfix_qa.warranty`: warranty rework linkage of new Incidents, the warranty failure
  rate report and the drone repair-audit selection hook.
* :mod:`~roadfix_qa.api` and :mod:`~roadfix_qa.tasks`: endpoints and Celery Beat timers.

The database side is Alembic revision ``0014`` in ``db/migrations``.
"""

from roadfix_qa.api import create_qa_router
from roadfix_qa.rules import (
    INSPECTION_OVERDUE_WORKING_DAYS,
    REPAIR_AUDIT_MILESTONES,
    InspectionSampler,
    RandomSampler,
    add_months,
    failure_rate_pct,
    inspection_due_at,
    inspection_selection,
    under_warranty,
    warranty_expires_on,
)
from roadfix_qa.service import (
    InMemoryQANotifier,
    Inspection,
    InspectionAlreadyRecorded,
    InspectionNotFound,
    InspectionOutcome,
    InspectionOverdueNotification,
    InspectionResultIn,
    InspectionResultRejected,
    InspectorNotIndependent,
    ProcessedWorkOrder,
    QANotifier,
    QAService,
    validate_inspection_result,
)
from roadfix_qa.warranty import (
    QA_ACTOR,
    AllRepairAudits,
    FailureRateGrouping,
    FailureRateReport,
    FailureRateRow,
    InMemoryRepairAuditRequester,
    NoRepairAudits,
    RepairAuditCandidate,
    RepairAuditRequester,
    RepairAuditSelector,
    ReworkLink,
    WarrantyService,
    WarrantyStart,
)

__all__ = [
    "INSPECTION_OVERDUE_WORKING_DAYS",
    "QA_ACTOR",
    "REPAIR_AUDIT_MILESTONES",
    "AllRepairAudits",
    "FailureRateGrouping",
    "FailureRateReport",
    "FailureRateRow",
    "InMemoryQANotifier",
    "InMemoryRepairAuditRequester",
    "Inspection",
    "InspectionAlreadyRecorded",
    "InspectionNotFound",
    "InspectionOutcome",
    "InspectionOverdueNotification",
    "InspectionResultIn",
    "InspectionResultRejected",
    "InspectionSampler",
    "InspectorNotIndependent",
    "NoRepairAudits",
    "ProcessedWorkOrder",
    "QANotifier",
    "QAService",
    "RandomSampler",
    "RepairAuditCandidate",
    "RepairAuditRequester",
    "RepairAuditSelector",
    "ReworkLink",
    "WarrantyService",
    "WarrantyStart",
    "add_months",
    "create_qa_router",
    "failure_rate_pct",
    "inspection_due_at",
    "inspection_selection",
    "under_warranty",
    "validate_inspection_result",
    "warranty_expires_on",
]
