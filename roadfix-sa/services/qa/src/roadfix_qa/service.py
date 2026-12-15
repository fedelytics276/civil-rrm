"""Inspection selection, inspection results and the inspection-overdue check (Requirements 11.1-11.6).

:class:`QAService` holds the logic; :mod:`roadfix_qa.api` and :mod:`roadfix_qa.tasks` only call
it. "Now" comes from the Audit_Log clock.

**Work_Order closure (11.1, 11.2).** :meth:`QAService.on_work_order_closed` handles the
``WorkOrderClosed`` event; because that event is not delivered durably,
:meth:`QAService.process_closed_work_orders` (Beat) processes every closed Work_Order without a
``qa_work_order`` row. :meth:`QAService.process_work_order` locks the Work_Order, returns at once
if it was processed (idempotent), then locks its Incidents in id order and, in Work_Order order,
for each Incident still ``repaired``:

* completes its open rework (11.4, 11.7) when the Work_Order went to the rework's Contractor;
* selects it for inspection (:func:`~roadfix_qa.rules.inspection_selection`): every High and
  Critical repair, each Low and Medium repair with one Bernoulli draw at the inspection sample
  rate of the Work_Order's configuration snapshot (18.5). The ``inspection`` row is ``pending``,
  due 10 working days after the closure (11.6); the Incident stays ``repaired``;
* otherwise sets the Incident ``closed`` and starts its Warranty_Period on the closure date with
  the Work_Order's Warranty_Period.

One ``qa_work_order`` row, one Audit_Log entry for it, one per inspection and one per closed
Incident (with the draw) commit together. After commit an ``IncidentStatusChanged`` (``repaired``
to ``closed``, cause ``closed without inspection``) is published per closed Incident.

**Inspection results (11.3-11.5, Property 43).** An Inspector (``inspection:record``) records
the result of the pending inspection of an Incident. A failure needs a reason and 1 to 10 photos
taken with the in-app camera (JPEG with embedded GPS location and capture timestamp); a pass
takes neither. Each failing field is reported together (:class:`InspectionResultRejected`).

*Independence (11.5).* The result is refused with :class:`InspectorNotIndependent` and nothing
changes when the user belongs to the Contractor or in-house team that did the repair: the user
holds a Contractor role binding for it (in the request's principal or in ``user_role_binding``),
or synchronised a repair record on the Work_Order (that user worked on the repair). The refusal
is recorded in the Audit_Log as a rejected attempt.

*Pass (11.3).* The inspection becomes ``passed``, the Incident ``closed``, and its
Warranty_Period starts on the SAST date of the decision with the Warranty_Period in force for
the Authority then. *Fail (11.4).* The inspection becomes ``failed`` with the reason and photos,
and the Incident is reopened ``assigned``, with an open ``rework_assignment`` (cause ``failed
inspection``) to the original Contractor or in-house team at R0. The original Work_Order stays
closed: its ``closed_at`` and costs are the record of the first repair, and Finance has
counted them. The rework is done on a new Work_Order, which the Work_Order_Service only lets go
to that Contractor and only closes at R0. The Incident's Authority, ``assigned_at`` and
``verified_at`` are unchanged, so its repair SLA keeps running from verification.
The Audit_Log gets the Inspector, the result and the date on the inspection and the status
change on the Incident; after commit an ``IncidentStatusChanged`` (cause ``inspection passed``
or ``inspection failed``) is published.

**Inspection overdue (11.6).** :meth:`QAService.mark_overdue_inspections` (Beat) marks each
pending inspection past its due time "inspection overdue" (``overdue_marked_at``, shown by
:meth:`QAService.overdue_inspections` on the Authority_Dashboard) with an Audit_Log entry, and
hands one notification for the Authority's Roads_Manager to the pluggable :class:`QANotifier`.
The row is the outbox: a notification not accepted is retried by the next sweep.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.clock import to_sast
from roadfix_common.config import config_in_force
from roadfix_common.domain import (
    DomainModel,
    IncidentStatus,
    InspectionResult,
    InspectionSelection,
    InspectionStatus,
    ReworkCause,
    Severity,
    WarrantyStartCause,
    WorkOrderStatus,
)
from roadfix_common.events import (
    IncidentStatusChanged,
    InMemoryStatusChangeBus,
    StatusChangeCause,
    StatusChangePublisher,
)
from roadfix_common.work_order_events import WorkOrderClosed, WorkOrderEvent
from roadfix_common.working_days import WorkingDayCalendar
from roadfix_reporting.photos import CapturedPhoto, InMemoryPhotoStore, PhotoStore
from roadfix_reporting.validation import PhotoIn, field_path
from roadfix_work_orders.service import WorkOrder, load_work_order
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_qa.rules import InspectionSampler, RandomSampler, inspection_due_at, inspection_selection
from roadfix_qa.warranty import (
    DEFAULT_BATCH_SIZE,
    INCIDENT_RECORD_TYPE,
    QA_ACTOR,
    WarrantyStart,
    insert_rework,
    start_warranty,
)

logger = logging.getLogger(__name__)

INSPECTION_RECORD_TYPE = "inspection"
QA_WORK_ORDER_RECORD_TYPE = "qa_work_order"
RECORD_PERMISSION = Permission.INSPECTION_RECORD
DASHBOARD_PERMISSION = Permission.AUTHORITY_DASHBOARD_READ
MAX_FAILURE_PHOTOS = 10
MAX_FAILURE_REASON = 1000
NOT_INDEPENDENT_MESSAGE = (
    "The Inspector is not independent of the repair: you belong to the Contractor or in-house team that did it."
)


# --- Errors -------------------------------------------------------------------------------------


class FieldError(DomainModel):
    field: str
    message: str


class InspectionNotFound(LookupError):
    """The Incident has no inspection."""


class InspectionAlreadyRecorded(RuntimeError):
    """The Incident's inspection already has a result; nothing was changed."""


class InspectionResultRejected(ValueError):
    """The result was not recorded; ``errors`` names each failing field (11.4)."""

    def __init__(self, errors: Sequence[FieldError]) -> None:
        if not errors:
            raise ValueError("a rejected inspection result needs at least one error")
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in self.errors))


class InspectorNotIndependent(PermissionError):
    """The user belongs to the Contractor or in-house team that did the repair (11.5)."""

    def __init__(self) -> None:
        super().__init__(NOT_INDEPENDENT_MESSAGE)


# --- Inspection result input --------------------------------------------------------------------


class InspectionResultIn(BaseModel):
    """``POST /inspections/{incident_id}/result`` body (11.3, 11.4)."""

    model_config = ConfigDict(extra="forbid")

    result: InspectionResult
    failure_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_FAILURE_REASON)] | None = None
    photos: list[PhotoIn] = Field(default_factory=list, description="In-app photos of the failed repair")


@dataclass(frozen=True, slots=True)
class ValidatedResult:
    result: InspectionResult
    failure_reason: str | None
    photos: tuple[CapturedPhoto, ...]


def validate_inspection_result(payload: Any) -> ValidatedResult:
    """The validated result, or :class:`InspectionResultRejected` naming each failing field."""
    if isinstance(payload, InspectionResultIn):
        model = payload
    elif not isinstance(payload, Mapping):
        raise InspectionResultRejected([FieldError(field="body", message="The inspection result must be a JSON object.")])
    else:
        try:
            model = InspectionResultIn.model_validate(payload)
        except ValidationError as exc:
            raise InspectionResultRejected(
                [FieldError(field=field_path(tuple(e["loc"])), message=e["msg"]) for e in exc.errors()]
            ) from exc
    errors: list[FieldError] = []
    reason = model.failure_reason or None
    if model.result is InspectionResult.FAIL:
        if reason is None:
            errors.append(FieldError(field="failure_reason", message="Give the reason the repair failed inspection"))
        if not model.photos:
            errors.append(
                FieldError(
                    field="photos",
                    message="Add at least one photo taken with the in-app camera, with GPS location and timestamp",
                )
            )
        elif len(model.photos) > MAX_FAILURE_PHOTOS:
            errors.append(
                FieldError(field="photos", message=f"Add at most {MAX_FAILURE_PHOTOS} photos; {len(model.photos)} were added")
            )
    else:
        if reason is not None:
            errors.append(FieldError(field="failure_reason", message="Only a failed inspection has a failure reason"))
        if model.photos:
            errors.append(FieldError(field="photos", message="Only a failed inspection has failure photos"))
    if errors:
        raise InspectionResultRejected(errors)
    return ValidatedResult(model.result, reason, tuple(p.photo for p in model.photos))


# --- Models -------------------------------------------------------------------------------------


class Inspection(DomainModel):
    inspection_id: UUID
    work_order_id: UUID
    incident_id: UUID
    authority_id: str
    contractor_id: UUID
    severity: Severity | None
    selection: InspectionSelection
    selected_at: datetime
    work_order_closed_at: datetime
    due_at: datetime
    status: InspectionStatus
    result_at: datetime | None = None
    inspector: str | None = None
    failure_reason: str | None = None
    overdue: bool = False
    """Marked "inspection overdue" (11.6) and still without a result."""
    failure_photo_keys: tuple[str, ...] = ()


class InspectionOutcome(DomainModel):
    """A recorded result: the inspection, and the warranty (pass) or rework (fail) it led to."""

    inspection: Inspection
    incident_status: IncidentStatus
    warranty: WarrantyStart | None = None
    rework_id: UUID | None = None
    rework_contractor_id: UUID | None = None
    rework_repair_cost: Decimal | None = None


class ProcessedWorkOrder(DomainModel):
    """What the QA_Service did with one closed Work_Order (11.1, 11.2)."""

    work_order_id: UUID
    sample_rate_pct: Decimal
    inspections: tuple[Inspection, ...]
    warranties: tuple[WarrantyStart, ...]
    completed_rework_ids: tuple[UUID, ...] = ()
    skipped_incident_ids: tuple[UUID, ...] = ()
    """Incidents no longer ``repaired`` when processed; left unchanged."""


@dataclass(frozen=True, slots=True)
class InspectionOverdueNotification:
    """Tell the Authority's Roads_Manager that an inspection is overdue (11.6)."""

    inspection_id: UUID
    incident_id: UUID
    work_order_id: UUID
    authority_id: str
    due_at: datetime
    marked_at: datetime


@runtime_checkable
class QANotifier(Protocol):
    """Delivers QA notifications (the Notification_Service once task 14.3 provides it).

    Raise to leave the notification pending for the next sweep; ignore a repeated
    ``inspection_id`` (delivery is at least once).
    """

    def notify(self, notification: InspectionOverdueNotification) -> None: ...


class InMemoryQANotifier:
    """Keeps delivered notifications in :attr:`notifications`; the default and the test double."""

    def __init__(self) -> None:
        self.notifications: list[InspectionOverdueNotification] = []

    def notify(self, notification: InspectionOverdueNotification) -> None:
        self.notifications.append(notification)


@dataclass(frozen=True, slots=True)
class ClosedWorkOrderSweepResult:
    processed: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class OverdueSweepResult:
    marked: int = 0
    notified: int = 0
    failed: int = 0


# --- SQL ----------------------------------------------------------------------------------------


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_PENDING = _literal(InspectionStatus.PENDING.value)

_PROCESSED = text("SELECT 1 FROM qa_work_order WHERE work_order_id = :id")
_LOCK_LINES = text(
    "SELECT l.position, i.id, i.status, i.severity FROM work_order_line l JOIN incident i ON i.id = l.incident_id"
    " WHERE l.work_order_id = :id ORDER BY i.id FOR UPDATE OF i"
)
_COMPLETE_REWORK = text(
    "UPDATE rework_assignment SET completed_work_order_id = :work_order_id, completed_at = :now"
    " WHERE incident_id = :incident_id AND completed_work_order_id IS NULL AND contractor_id = :contractor_id"
    " RETURNING id, cause"
)
_SET_STATUS = text("UPDATE incident SET status = :status, updated_at = :now WHERE id = :id")
_INSERT_INSPECTION = text(
    """
    INSERT INTO inspection (id, work_order_id, incident_id, authority_id, contractor_id, severity, selection,
                            selected_at, work_order_closed_at, due_at)
    VALUES (:id, :work_order_id, :incident_id, :authority_id, :contractor_id, :severity, :selection,
            :now, :closed_at, :due_at)
    """
)
_INSERT_PROCESSED = text(
    "INSERT INTO qa_work_order (work_order_id, processed_at, sample_rate_pct, config_version, selected_count,"
    " closed_count) VALUES (:id, :now, :rate, :version, :selected, :closed)"
)
_UNPROCESSED = text(
    f"SELECT o.id FROM work_order o WHERE o.status = {_literal(WorkOrderStatus.CLOSED.value)}"
    " AND NOT EXISTS (SELECT 1 FROM qa_work_order q WHERE q.work_order_id = o.id)"
    " ORDER BY o.closed_at, o.id LIMIT :limit"
)
_INSPECTION_COLUMNS = (
    "id, work_order_id, incident_id, authority_id, contractor_id, severity, selection, selected_at,"
    " work_order_closed_at, due_at, status, result_at, inspector, failure_reason, overdue_marked_at"
)
_LATEST_INSPECTION = text(
    f"SELECT {_INSPECTION_COLUMNS} FROM inspection WHERE incident_id = :id ORDER BY selected_at DESC, id DESC LIMIT 1"
)
_LOCK_INSPECTION = text(f"SELECT {_INSPECTION_COLUMNS} FROM inspection WHERE id = :id FOR UPDATE")
_INSPECTION_BY_ID = text(f"SELECT {_INSPECTION_COLUMNS} FROM inspection WHERE id = :id")
_FAILURE_PHOTO_KEYS = text(
    "SELECT storage_key FROM inspection_failure_photo WHERE inspection_id = :id ORDER BY position"
)
_LOCK_INCIDENT = text("SELECT id, status, severity, authority_id FROM incident WHERE id = :id FOR UPDATE")
_RECORD_RESULT = text(
    "UPDATE inspection SET status = :status, result_at = :now, inspector = :inspector, failure_reason = :reason"
    " WHERE id = :id"
)
_INSERT_FAILURE_PHOTO = text(
    """
    INSERT INTO inspection_failure_photo (inspection_id, position, storage_key, content_type, byte_size, sha256,
                                          captured_at, location)
    VALUES (:inspection_id, :position, :storage_key, :content_type, :byte_size, :sha256, :captured_at,
            ST_SetSRID(ST_MakePoint(:longitude, :latitude), 4326))
    """
)
_MEMBER_OF_REPAIR_TEAM = text(
    """
    SELECT EXISTS (SELECT 1 FROM user_role_binding b JOIN app_user u ON u.id = b.user_id
                   WHERE b.contractor_id = :contractor_id
                     AND (u.subject = :subject OR u.id = CAST(:user_id AS uuid)))
        OR EXISTS (SELECT 1 FROM repair_record r WHERE r.work_order_id = :work_order_id AND r.synced_by = :subject)
    """
)
_DUE_FOR_OVERDUE = text(
    f"SELECT {_INSPECTION_COLUMNS} FROM inspection"
    f" WHERE status = {_PENDING} AND overdue_marked_at IS NULL AND due_at <= :now"
    " ORDER BY due_at, id LIMIT :limit FOR UPDATE SKIP LOCKED"
)
_MARK_OVERDUE = text("UPDATE inspection SET overdue_marked_at = :now WHERE id = :id")
_UNNOTIFIED = text(
    "SELECT id, incident_id, work_order_id, authority_id, due_at, overdue_marked_at FROM inspection"
    f" WHERE status = {_PENDING} AND overdue_marked_at IS NOT NULL AND overdue_notified_at IS NULL"
    " ORDER BY overdue_marked_at, id LIMIT :limit FOR UPDATE SKIP LOCKED"
)
_NOTIFIED = text("UPDATE inspection SET overdue_notified_at = :now, overdue_notify_error = NULL WHERE id = :id")
_NOTIFY_FAILED = text("UPDATE inspection SET overdue_notify_error = :error WHERE id = :id")
_OVERDUE_OF_AUTHORITY = text(
    f"SELECT {_INSPECTION_COLUMNS} FROM inspection"
    f" WHERE authority_id = :authority_id AND status = {_PENDING} AND overdue_marked_at IS NOT NULL"
    " ORDER BY due_at, id"
)
_PENDING_INSPECTIONS = text(
    f"SELECT {_INSPECTION_COLUMNS} FROM inspection WHERE status = {_PENDING}"
    " AND (CAST(:authority_id AS text) IS NULL OR authority_id = :authority_id)"
    " ORDER BY due_at, id LIMIT :limit"
)


def _severity(value: str | None) -> Severity | None:
    return None if value is None else Severity(value)


def _inspection(row: Any, photo_keys: Sequence[str] = ()) -> Inspection:
    status = InspectionStatus(row.status)
    return Inspection(
        inspection_id=row.id,
        work_order_id=row.work_order_id,
        incident_id=row.incident_id,
        authority_id=row.authority_id,
        contractor_id=row.contractor_id,
        severity=_severity(row.severity),
        selection=InspectionSelection(row.selection),
        selected_at=to_sast(row.selected_at),
        work_order_closed_at=to_sast(row.work_order_closed_at),
        due_at=to_sast(row.due_at),
        status=status,
        result_at=None if row.result_at is None else to_sast(row.result_at),
        inspector=row.inspector,
        failure_reason=row.failure_reason,
        overdue=status is InspectionStatus.PENDING and row.overdue_marked_at is not None,
        failure_photo_keys=tuple(photo_keys),
    )


# --- Service ------------------------------------------------------------------------------------


class QAService:
    """Selects repairs for inspection, records inspection results and flags overdue inspections."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        sampler: InspectionSampler | None = None,
        working_days: WorkingDayCalendar | None = None,
        photos: PhotoStore | None = None,
        publisher: StatusChangePublisher | None = None,
        notifier: QANotifier | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        self._factory = factory
        self._access = access
        self.sampler: InspectionSampler = sampler if sampler is not None else RandomSampler()
        self.working_days = working_days if working_days is not None else WorkingDayCalendar()
        self.photos: PhotoStore = photos if photos is not None else InMemoryPhotoStore()
        self.publisher: StatusChangePublisher = publisher if publisher is not None else InMemoryStatusChangeBus()
        self.notifier: QANotifier = notifier if notifier is not None else InMemoryQANotifier()
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    # -- Work_Order closure (11.1, 11.2) ---------------------------------------------------------

    def on_work_order_closed(self, event: WorkOrderEvent) -> None:
        """Work_Order event handler; the closed Work_Order sweep retries a failure."""
        if not isinstance(event, WorkOrderClosed):
            return
        try:
            self.process_work_order(event.work_order_id)
        except Exception:
            logger.exception("QA processing of closed Work_Order %s failed; the sweep will retry", event.work_order_id)

    def process_closed_work_orders(self, limit: int | None = None) -> ClosedWorkOrderSweepResult:
        """Sweep: process every closed Work_Order the QA_Service has not processed yet."""
        with self._factory() as session:
            ids = session.execute(_UNPROCESSED, {"limit": limit or self._batch_size}).scalars().all()
        processed = failed = 0
        for work_order_id in ids:
            try:
                if self.process_work_order(work_order_id) is not None:
                    processed += 1
            except Exception:
                logger.exception("QA processing of closed Work_Order %s failed", work_order_id)
                failed += 1
        return ClosedWorkOrderSweepResult(processed=processed, failed=failed)

    def process_work_order(self, work_order_id: UUID) -> ProcessedWorkOrder | None:
        """Select inspections and close the other repairs of a closed Work_Order (11.1, 11.2).

        Returns ``None`` when the Work_Order is unknown, not closed or already processed.
        """
        try:
            with audited_transaction(self._factory, self.audit) as tx:
                connection = tx.session.connection()
                order = load_work_order(connection, work_order_id, for_update=True)
                if (
                    order is None
                    or order.status is not WorkOrderStatus.CLOSED
                    or connection.execute(_PROCESSED, {"id": work_order_id}).first() is not None
                ):
                    raise _NothingToDo
                result, events = self._process(tx, connection, order, self.audit.clock.now())
        except _NothingToDo:
            return None
        for event in events:
            self._publish(event)
        return result

    def _process(
        self, tx: Any, connection: Connection, order: WorkOrder, now: datetime
    ) -> tuple[ProcessedWorkOrder, list[IncidentStatusChanged]]:
        assert order.closed_at is not None
        closed_at = to_sast(order.closed_at)
        rate = order.config.inspection_sample_rate_pct
        due_at = inspection_due_at(closed_at, self.working_days)
        lines = sorted(connection.execute(_LOCK_LINES, {"id": order.work_order_id}).all(), key=lambda r: r.position)
        inspections: list[Inspection] = []
        warranties: list[WarrantyStart] = []
        completed: list[UUID] = []
        skipped: list[UUID] = []
        events: list[IncidentStatusChanged] = []
        for row in lines:
            if row.status != IncidentStatus.REPAIRED.value:
                skipped.append(row.id)
                continue
            severity = _severity(row.severity)
            completed += connection.execute(
                _COMPLETE_REWORK,
                {
                    "work_order_id": order.work_order_id,
                    "now": now,
                    "incident_id": row.id,
                    "contractor_id": order.contractor_id,
                },
            ).scalars()
            selection = inspection_selection(severity, rate, self.sampler)
            if selection is not None:
                inspections.append(self._select(tx, connection, order, row.id, severity, selection, due_at, now))
            else:
                warranty, event = self._close_unselected(tx, connection, order, row.id, severity, closed_at, now)
                warranties.append(warranty)
                events.append(event)
        connection.execute(
            _INSERT_PROCESSED,
            {
                "id": order.work_order_id,
                "now": now,
                "rate": rate,
                "version": order.config.version,
                "selected": len(inspections),
                "closed": len(warranties),
            },
        )
        tx.record(
            AuditRecord(
                actor=QA_ACTOR,
                action_type=AuditActionType.CREATE,
                record_type=QA_WORK_ORDER_RECORD_TYPE,
                record_id=str(order.work_order_id),
                new_value={
                    "inspection_sample_rate_pct": rate,
                    "config_version": order.config.version,
                    "selected_incident_ids": [str(i.incident_id) for i in inspections],
                    "closed_incident_ids": [str(w.incident_id) for w in warranties],
                    "completed_rework_ids": [str(i) for i in completed],
                    "skipped_incident_ids": [str(i) for i in skipped],
                },
            )
        )
        result = ProcessedWorkOrder(
            work_order_id=order.work_order_id,
            sample_rate_pct=rate,
            inspections=tuple(inspections),
            warranties=tuple(warranties),
            completed_rework_ids=tuple(completed),
            skipped_incident_ids=tuple(skipped),
        )
        return result, events

    def _select(
        self,
        tx: Any,
        connection: Connection,
        order: WorkOrder,
        incident_id: UUID,
        severity: Severity | None,
        selection: InspectionSelection,
        due_at: datetime,
        now: datetime,
    ) -> Inspection:
        assert order.closed_at is not None
        inspection_id = uuid4()
        connection.execute(
            _INSERT_INSPECTION,
            {
                "id": inspection_id,
                "work_order_id": order.work_order_id,
                "incident_id": incident_id,
                "authority_id": order.authority_id,
                "contractor_id": order.contractor_id,
                "severity": None if severity is None else severity.value,
                "selection": selection.value,
                "now": now,
                "closed_at": order.closed_at,
                "due_at": due_at,
            },
        )
        tx.record(
            AuditRecord(
                actor=QA_ACTOR,
                action_type=AuditActionType.CREATE,
                record_type=INSPECTION_RECORD_TYPE,
                record_id=str(inspection_id),
                new_value={
                    "status": InspectionStatus.PENDING,
                    "work_order_id": order.work_order_id,
                    "incident_id": incident_id,
                    "contractor_id": order.contractor_id,
                    "severity": severity,
                    "selection": selection,
                    "inspection_sample_rate_pct": order.config.inspection_sample_rate_pct,
                    "due_at": due_at,
                },
            )
        )
        row = connection.execute(_INSPECTION_BY_ID, {"id": inspection_id}).one()
        return _inspection(row)

    def _close_unselected(
        self,
        tx: Any,
        connection: Connection,
        order: WorkOrder,
        incident_id: UUID,
        severity: Severity | None,
        closed_at: datetime,
        now: datetime,
    ) -> tuple[WarrantyStart, IncidentStatusChanged]:
        connection.execute(_SET_STATUS, {"status": IncidentStatus.CLOSED.value, "now": now, "id": incident_id})
        warranty = start_warranty(
            connection,
            work_order_id=order.work_order_id,
            incident_id=incident_id,
            authority_id=order.authority_id,
            contractor_id=order.contractor_id,
            cause=WarrantyStartCause.CLOSED_WITHOUT_INSPECTION,
            started_at=closed_at,
            period_months=order.config.warranty_period_months,
            config_version=order.config.version,
        )
        cause = StatusChangeCause.CLOSED_WITHOUT_INSPECTION
        entry = tx.record(
            AuditRecord(
                actor=QA_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(incident_id),
                previous_value={"status": IncidentStatus.REPAIRED},
                new_value={
                    "status": IncidentStatus.CLOSED,
                    "cause": cause,
                    "work_order_id": order.work_order_id,
                    "selected_for_inspection": False,
                    "inspection_sample_rate_pct": order.config.inspection_sample_rate_pct,
                    "warranty": warranty.model_dump(mode="json"),
                },
            )
        )
        event = IncidentStatusChanged(
            incident_id=incident_id,
            previous_status=IncidentStatus.REPAIRED,
            new_status=IncidentStatus.CLOSED,
            changed_at=entry.occurred_at,
            actor=QA_ACTOR,
            cause=cause,
            audit_entry_id=entry.id,
            authority_id=order.authority_id,
            severity=severity,
            work_order_id=order.work_order_id,
        )
        return warranty, event

    # -- inspection results (11.3-11.5) ----------------------------------------------------------

    def record_inspection(self, principal: Principal, incident_id: UUID, payload: Any) -> InspectionOutcome:
        """Record the Inspector's pass or fail of the Incident's pending inspection.

        Raises ``AccessDenied``, :class:`InspectionResultRejected`, :class:`InspectionNotFound`,
        :class:`InspectionAlreadyRecorded`, :class:`InspectorNotIndependent` or ``AuditWriteError``.
        """
        self._access.require(principal, RECORD_PERMISSION, ResourceRef(INSPECTION_RECORD_TYPE, str(incident_id)))
        result = validate_inspection_result(payload)
        with self._factory() as session:
            connection = session.connection()
            row = connection.execute(_LATEST_INSPECTION, {"id": incident_id}).one_or_none()
            if row is None:
                raise InspectionNotFound(f"Incident {incident_id} has no inspection")
            scope = ResourceScope(authority_id=row.authority_id, contractor_id=row.contractor_id)
            self._access.authorize(principal, RECORD_PERMISSION, ResourceRef(INSPECTION_RECORD_TYPE, str(row.id), scope))
            if row.status != InspectionStatus.PENDING.value:
                raise InspectionAlreadyRecorded(f"The inspection of Incident {incident_id} is already {row.status}")
            member = self._member_of_repair_team(connection, principal, row)
        if member:
            self._record_not_independent(principal, row, result)
            raise InspectorNotIndependent()

        stored: list[str] = []
        outcome: InspectionOutcome | None = None
        try:
            for position, photo in enumerate(result.photos, start=1):
                key = f"inspections/{row.id}/{uuid4()}-{position}.jpg"
                self.photos.put(key, photo.content, photo.content_type)
                stored.append(key)
            outcome, event = self._store_result(principal, row.id, result, stored)
        finally:
            if outcome is None:
                self._discard(stored)
        self._publish(event)
        return outcome

    @staticmethod
    def _member_of_repair_team(connection: Connection, principal: Principal, row: Any) -> bool:
        """Whether the user belongs to the Contractor or in-house team that did the repair (11.5)."""
        if any(b.contractor_id == row.contractor_id for b in principal.bindings):
            return True
        params = {
            "contractor_id": row.contractor_id,
            "subject": principal.subject,
            "user_id": principal.user_id,
            "work_order_id": row.work_order_id,
        }
        return bool(connection.execute(_MEMBER_OF_REPAIR_TEAM, params).scalar_one())

    def _record_not_independent(self, principal: Principal, row: Any, result: ValidatedResult) -> None:
        record = AuditRecord(
            actor=principal.subject,
            action_type=AuditActionType.REJECTED_ATTEMPT,
            record_type=INSPECTION_RECORD_TYPE,
            record_id=str(row.id),
            new_value={
                "attempted": "record inspection result",
                "result": result.result,
                "reason": "inspector not independent of the repair",
                "contractor_id": row.contractor_id,
                "incident_id": row.incident_id,
            },
        )
        try:
            with self._factory() as session, session.begin():
                self.audit.append(session, record)
        except Exception:
            logger.exception("could not record the refused inspection result of %s", principal.subject)

    def _store_result(
        self, principal: Principal, inspection_id: UUID, result: ValidatedResult, keys: Sequence[str]
    ) -> tuple[InspectionOutcome, IncidentStatusChanged]:
        passed = result.result is InspectionResult.PASS
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            now = self.audit.clock.now()
            row = connection.execute(_LOCK_INSPECTION, {"id": inspection_id}).one()
            if row.status != InspectionStatus.PENDING.value:
                raise InspectionAlreadyRecorded(f"The inspection of Incident {row.incident_id} is already {row.status}")
            incident = connection.execute(_LOCK_INCIDENT, {"id": row.incident_id}).one()
            if incident.status != IncidentStatus.REPAIRED.value:
                raise InspectionAlreadyRecorded(f'Incident {row.incident_id} is "{incident.status}", no longer repaired')
            status = InspectionStatus.PASSED if passed else InspectionStatus.FAILED
            connection.execute(
                _RECORD_RESULT,
                {
                    "status": status.value,
                    "now": now,
                    "inspector": principal.subject,
                    "reason": result.failure_reason,
                    "id": inspection_id,
                },
            )
            for position, (photo, key) in enumerate(zip(result.photos, keys, strict=True), start=1):
                connection.execute(
                    _INSERT_FAILURE_PHOTO,
                    {
                        "inspection_id": inspection_id,
                        "position": position,
                        "storage_key": key,
                        "content_type": photo.content_type,
                        "byte_size": len(photo.content),
                        "sha256": photo.sha256,
                        "captured_at": photo.metadata.captured_at,
                        "longitude": photo.metadata.longitude,
                        "latitude": photo.metadata.latitude,
                    },
                )
            tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CHANGE,
                    record_type=INSPECTION_RECORD_TYPE,
                    record_id=str(inspection_id),
                    previous_value={"status": InspectionStatus.PENDING},
                    new_value={
                        "status": status,
                        "result": result.result,
                        "inspector": principal.subject,
                        "result_at": now,
                        "result_date": now.date().isoformat(),
                        "incident_id": row.incident_id,
                        "failure_reason": result.failure_reason,
                        "failure_photo_keys": list(keys),
                    },
                )
            )
            if passed:
                outcome, cause = self._pass(connection, row, now), StatusChangeCause.INSPECTION_PASSED
            else:
                outcome, cause = self._fail(connection, row, principal, now), StatusChangeCause.INSPECTION_FAILED
            entry = tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CHANGE,
                    record_type=INCIDENT_RECORD_TYPE,
                    record_id=str(row.incident_id),
                    previous_value={"status": IncidentStatus.REPAIRED},
                    new_value={
                        "status": outcome.incident_status,
                        "cause": cause,
                        "inspection_id": inspection_id,
                        "work_order_id": row.work_order_id,
                        "warranty": None if outcome.warranty is None else outcome.warranty.model_dump(mode="json"),
                        "rework_id": outcome.rework_id,
                        "rework_contractor_id": outcome.rework_contractor_id,
                        "rework_repair_cost": outcome.rework_repair_cost,
                    },
                )
            )
            saved = connection.execute(_INSPECTION_BY_ID, {"id": inspection_id}).one()
            outcome = outcome.model_copy(update={"inspection": _inspection(saved, keys)})
        event = IncidentStatusChanged(
            incident_id=row.incident_id,
            previous_status=IncidentStatus.REPAIRED,
            new_status=outcome.incident_status,
            changed_at=entry.occurred_at,
            actor=principal.subject,
            cause=cause,
            audit_entry_id=entry.id,
            authority_id=incident.authority_id,
            severity=_severity(incident.severity),
            work_order_id=row.work_order_id,
        )
        return outcome, event

    def _pass(self, connection: Connection, row: Any, now: datetime) -> InspectionOutcome:
        """Close the Incident and start its Warranty_Period on the decision date (11.3)."""
        connection.execute(_SET_STATUS, {"status": IncidentStatus.CLOSED.value, "now": now, "id": row.incident_id})
        config = config_in_force(connection, row.authority_id, now)
        warranty = start_warranty(
            connection,
            work_order_id=row.work_order_id,
            incident_id=row.incident_id,
            authority_id=row.authority_id,
            contractor_id=row.contractor_id,
            cause=WarrantyStartCause.INSPECTION_PASSED,
            started_at=now,
            period_months=config.warranty_period_months,
            config_version=config.version,
            inspection_id=row.id,
        )
        return InspectionOutcome(inspection=_inspection(row), incident_status=IncidentStatus.CLOSED, warranty=warranty)

    @staticmethod
    def _fail(connection: Connection, row: Any, principal: Principal, now: datetime) -> InspectionOutcome:
        """Reopen the Incident ``assigned`` for rework by the original Contractor at R0 (11.4)."""
        connection.execute(_SET_STATUS, {"status": IncidentStatus.ASSIGNED.value, "now": now, "id": row.incident_id})
        rework_id, cost = insert_rework(
            connection,
            incident_id=row.incident_id,
            authority_id=row.authority_id,
            contractor_id=row.contractor_id,
            cause=ReworkCause.FAILED_INSPECTION,
            original_work_order_id=row.work_order_id,
            now=now,
            actor=principal.subject,
            inspection_id=row.id,
        )
        return InspectionOutcome(
            inspection=_inspection(row),
            incident_status=IncidentStatus.ASSIGNED,
            rework_id=rework_id,
            rework_contractor_id=row.contractor_id,
            rework_repair_cost=cost,
        )

    def pending_inspections(
        self, principal: Principal, *, authority_id: str | None = None, limit: int = 100
    ) -> list[Inspection]:
        """Inspections waiting for a result, earliest due first (``inspection:record``)."""
        self._access.require(principal, RECORD_PERMISSION, ResourceRef(INSPECTION_RECORD_TYPE, "pending"))
        with self._factory() as session:
            rows = session.execute(_PENDING_INSPECTIONS, {"authority_id": authority_id, "limit": limit}).all()
        return [_inspection(r) for r in rows]

    # -- inspection overdue (11.6) ---------------------------------------------------------------

    def overdue_inspections(self, principal: Principal, authority_id: str) -> list[Inspection]:
        """The Authority's "inspection overdue" Incidents for the Authority_Dashboard."""
        resource = ResourceRef(INSPECTION_RECORD_TYPE, "overdue", ResourceScope(authority_id=authority_id))
        self._access.require(principal, DASHBOARD_PERMISSION, resource)
        self._access.authorize(principal, DASHBOARD_PERMISSION, resource)
        with self._factory() as session:
            rows = session.execute(_OVERDUE_OF_AUTHORITY, {"authority_id": authority_id}).all()
        return [_inspection(r) for r in rows]

    def mark_overdue_inspections(self) -> OverdueSweepResult:
        """Sweep: mark pending inspections past their due time and notify the Roads_Manager."""
        marked = 0
        while True:
            with self._factory() as session, session.begin():
                connection = session.connection()
                now = self.audit.clock.now()
                rows = connection.execute(_DUE_FOR_OVERDUE, {"now": now, "limit": self._batch_size}).all()
                for row in rows:
                    connection.execute(_MARK_OVERDUE, {"id": row.id, "now": now})
                    self.audit.append(
                        session,
                        AuditRecord(
                            actor=QA_ACTOR,
                            action_type=AuditActionType.CHANGE,
                            record_type=INSPECTION_RECORD_TYPE,
                            record_id=str(row.id),
                            previous_value={"inspection_overdue": False},
                            new_value={
                                "inspection_overdue": True,
                                "incident_id": row.incident_id,
                                "authority_id": row.authority_id,
                                "due_at": to_sast(row.due_at),
                            },
                        ),
                    )
                    marked += 1
            if len(rows) < self._batch_size:
                break
        delivery = self.deliver_overdue_notifications()
        return OverdueSweepResult(marked=marked, notified=delivery.notified, failed=delivery.failed)

    def deliver_overdue_notifications(self) -> OverdueSweepResult:
        """Hand each undelivered overdue notification to the notifier; a refused one stays pending."""
        notified = failed = 0
        with self._factory() as session, session.begin():
            connection = session.connection()
            for row in connection.execute(_UNNOTIFIED, {"limit": self._batch_size}).all():
                notification = InspectionOverdueNotification(
                    inspection_id=row.id,
                    incident_id=row.incident_id,
                    work_order_id=row.work_order_id,
                    authority_id=row.authority_id,
                    due_at=to_sast(row.due_at),
                    marked_at=to_sast(row.overdue_marked_at),
                )
                try:
                    self.notifier.notify(notification)
                except Exception as exc:
                    logger.warning("inspection overdue notification %s not delivered", row.id, exc_info=True)
                    connection.execute(_NOTIFY_FAILED, {"id": row.id, "error": f"{type(exc).__name__}: {exc}"[:500]})
                    failed += 1
                    continue
                connection.execute(_NOTIFIED, {"id": row.id, "now": self.audit.clock.now()})
                notified += 1
        return OverdueSweepResult(notified=notified, failed=failed)

    # -- helpers ---------------------------------------------------------------------------------

    def _publish(self, event: IncidentStatusChanged) -> None:
        try:
            self.publisher.publish(event)
        except Exception:
            logger.exception("could not publish status change %s of Incident %s", event.event_id, event.incident_id)

    def _discard(self, keys: Sequence[str]) -> None:
        for key in keys:
            try:
                self.photos.delete(key)
            except Exception:
                logger.warning("could not remove unreferenced inspection photo %s", key, exc_info=True)


class _NothingToDo(Exception):
    """Rolls back a processing transaction that found nothing to do."""


__all__ = [
    "INSPECTION_RECORD_TYPE",
    "MAX_FAILURE_PHOTOS",
    "MAX_FAILURE_REASON",
    "NOT_INDEPENDENT_MESSAGE",
    "QA_WORK_ORDER_RECORD_TYPE",
    "ClosedWorkOrderSweepResult",
    "FieldError",
    "InMemoryQANotifier",
    "Inspection",
    "InspectionAlreadyRecorded",
    "InspectionNotFound",
    "InspectionOutcome",
    "InspectionOverdueNotification",
    "InspectionResultIn",
    "InspectionResultRejected",
    "InspectorNotIndependent",
    "OverdueSweepResult",
    "ProcessedWorkOrder",
    "QANotifier",
    "QAService",
    "ValidatedResult",
    "validate_inspection_result",
]
