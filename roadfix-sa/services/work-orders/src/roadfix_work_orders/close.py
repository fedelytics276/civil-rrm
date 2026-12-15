"""Repair records, Work_Order closure, cold-mix follow-ups and planned closures
(Requirements 10.3-10.7, 10.9, 10.11, 26.10).

:class:`WorkOrderClosingService` holds the logic; :mod:`roadfix_work_orders.api` only calls
it. "Now" comes from the Audit_Log clock. Every call first checks the role permission, then
loads the Work_Order (unknown: :class:`WorkOrderNotFound`) and authorises it against its
Authority and assigned Contractor or in-house team (a denied attempt is recorded in the
Audit_Log). A closed Work_Order refuses every change with :class:`WorkOrderNotOpen`.

**Repair records (10.3, 10.5).** The Field_App synchronises one record per Incident on the
Work_Order (``repair_evidence:submit``): arrival time, repair method, 1 to 20 materials, area
repaired (0.01 to 1,000.00 m2, to the cent of a metre), 1 to 50 crew members and the
Repair_Evidence, a before and an after photo taken with the in-app camera (JPEG with the
device GPS location and capture timestamp embedded; read with
:func:`roadfix_reporting.photos.inspect_photo`). :func:`validate_repair_record` refuses a
record with every failing field at once (:class:`RepairRecordRejected`), including a method
that is not on the approved list (:class:`~roadfix_common.domain.RepairMethod`, "not
approved"); the record stored before stays unchanged. A valid record replaces the stored
one, and the Audit_Log gets a ``create`` or ``change`` entry with the previous and new
content. A record identical to the stored one (same content digest: a retried sync) changes
nothing. Photos may be synchronised later in a new record; the record returned lists the
evidence problems a close would report (:attr:`RepairRecord.evidence_problems`), so the crew
sees them on site. Photo bytes go to the :class:`~roadfix_reporting.photos.PhotoStore` under
a new key per sync; a replaced record's photos are kept as evidence of what was submitted.

**Closing (10.4, 10.6, 10.7, 10.9).** ``work_order:update`` with a repair cost per Incident.
In one transaction the Work_Order is locked, then its Incidents in id order. The close is
refused with :class:`WorkOrderCloseRejected` and nothing changes (the Work_Order stays
``open``) if the request names an Incident that is not on the Work_Order or names one twice,
or if for any Incident (:func:`close_problems`):

* the before or the after photo is missing, or the repair record is missing;
* a photo's embedded GPS location is more than 30 m (geodesic) from the Incident location;
* the after photo timestamp is earlier than the before photo timestamp;
* the repair cost is missing, or outside R0.00 to R9,999,999.99 (or has fractions of a cent);
* the Incident is no longer ``scheduled``;
* the Incident is reworked by the original Contractor at R0 (an open ``rework_assignment`` of
  the QA_Service after a failed inspection or a warranty claim, 11.4, 11.7) and the cost is
  not R0.00.

Every failing Incident is returned with each failing item. Otherwise each line gets its
repair cost, each Incident becomes ``repaired`` and the Work_Order ``closed`` with
``closed_at``/``closed_by``. For each Incident repaired with a temporary method (cold-mix), a
follow-up Incident for permanent repair is created at the same GPS location with the same
Severity, owning Authority and Road_Segment, linked by ``incident.follow_up_of_incident_id``.
It is verified and ``assigned`` at closure time (so its repair SLA runs from the closure under
the Authority configuration then in force), gets an ``incident_assignment`` row of method
``cold-mix follow-up`` and a configuration snapshot (18.5), and is waiting for geographic
assignment, which ``on_incident_created`` triggers after commit (the assignment sweep catches a
lost call), as for Incidents created by the Dedup_Service.

The Audit_Log gets, in the same transaction, a ``change`` entry for the Work_Order, one per
repaired Incident (previous and new status, cost, method, follow-up) and a ``create`` entry
per follow-up Incident. After commit one :class:`~roadfix_common.events.IncidentStatusChanged`
(``scheduled`` to ``repaired``, cause ``work order closed``) is published per Incident, which
the Escalation_Service uses to mark a late repair (8.5), then one
:class:`~roadfix_common.work_order_events.WorkOrderClosed` for the QA_Service, the
Finance_Module and the Waze_Connector.

**Planned closures (10.11, 26.10).** ``work_order:update`` on an open Work_Order: a
Road_Segment, a start time and an end time later than the start. Each missing field and an
end not later than the start are reported together (:class:`PlannedClosureRejected`); so is a
Road_Segment that does not exist or is neither owned by the Work_Order's Authority nor matched
to one of its Incidents. Nothing is stored or published then. A recorded closure is audited
and announced after commit with
:class:`~roadfix_common.work_order_events.PlannedClosureRecorded` for the Waze_Connector.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
)
from pydantic_core import PydanticCustomError
from roadfix_common.audit import (
    AuditActionType,
    AuditedTransaction,
    AuditEntry,
    AuditLog,
    AuditRecord,
    audited_transaction,
)
from roadfix_common.auth import (
    AccessControl,
    Permission,
    Principal,
    ResourceRef,
    ResourceScope,
)
from roadfix_common.clock import to_sast
from roadfix_common.config import snapshot_incident
from roadfix_common.domain import (
    AssignmentMethod,
    DomainModel,
    IncidentStatus,
    RepairEvidenceKind,
    RepairMethod,
    Severity,
    WorkOrderStatus,
)
from roadfix_common.events import (
    IncidentStatusChanged,
    InMemoryStatusChangeBus,
    StatusChangeCause,
    StatusChangePublisher,
)
from roadfix_common.work_order_events import (
    InMemoryWorkOrderEventBus,
    PlannedClosureRecorded,
    WorkOrderClosed,
    WorkOrderClosedLine,
    WorkOrderEvent,
    WorkOrderEventPublisher,
)
from roadfix_reporting.photos import CapturedPhoto, InMemoryPhotoStore, PhotoStore
from roadfix_reporting.validation import PhotoIn, field_path
from sqlalchemy import Connection, Row, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_work_orders.service import (
    INCIDENT_RECORD_TYPE,
    WORK_ORDER_RECORD_TYPE,
    WorkOrder,
    load_work_order,
)

logger = logging.getLogger(__name__)

REPAIR_RECORD_RECORD_TYPE = "repair_record"
PLANNED_CLOSURE_RECORD_TYPE = "planned_closure"
WORK_ORDER_SERVICE_ACTOR = "work_order_service"
"""Audit_Log actor of follow-up Incidents created on closure (a Platform component name)."""

RECORD_PERMISSION = Permission.REPAIR_EVIDENCE_SUBMIT
READ_PERMISSION = Permission.WORK_ORDER_READ
UPDATE_PERMISSION = Permission.WORK_ORDER_UPDATE

MIN_AREA_M2 = Decimal("0.01")
MAX_AREA_M2 = Decimal("1000.00")
MIN_REPAIR_COST = Decimal("0.00")
MAX_REPAIR_COST = Decimal("9999999.99")
MAX_EVIDENCE_DISTANCE_M = 30.0
MAX_MATERIALS = 20
MAX_CREW = 50
MAX_TEXT_LENGTH = 200
_CENT = Decimal("0.01")

METHOD_NOT_APPROVED = 'The repair method "{method}" is not approved. Use one of: {approved}.'
APPROVED_METHODS = ", ".join(f'"{m.value}"' for m in RepairMethod)


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# --- Errors -------------------------------------------------------------------------------------


class FieldError(DomainModel):
    field: str
    message: str


class WorkOrderNotFound(LookupError):
    """No Work_Order has the identifier."""


class IncidentNotOnWorkOrder(LookupError):
    """The Incident is not on the Work_Order."""


class WorkOrderNotOpen(RuntimeError):
    """The Work_Order is closed; nothing was changed."""


class RepairRecordRejected(ValueError):
    """The repair record was not stored; the stored record is unchanged (10.3, 10.5)."""

    def __init__(self, errors: Sequence[FieldError]) -> None:
        if not errors:
            raise ValueError("a rejected repair record needs at least one error")
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in self.errors))


class PlannedClosureRejected(ValueError):
    """The planned closure was not recorded; nothing is published (26.10)."""

    def __init__(self, errors: Sequence[FieldError]) -> None:
        if not errors:
            raise ValueError("a rejected planned closure needs at least one error")
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in self.errors))


class CloseItem(StrEnum):
    """What failed for an Incident of a refused close (10.4, 10.9)."""

    REPAIR_RECORD = "repair record"
    BEFORE_PHOTO = "before photo"
    AFTER_PHOTO = "after photo"
    REPAIR_COST = "repair cost"
    INCIDENT_STATUS = "incident status"


class CloseReason(StrEnum):
    MISSING = "missing"
    TOO_FAR = "more than 30 m from the Incident"
    OUT_OF_ORDER = "after photo earlier than before photo"
    OUT_OF_RANGE = "outside R0.00 to R9,999,999.99"
    NOT_SCHEDULED = "not scheduled"
    REWORK_AT_R0 = "rework at R0"
    """The Incident is a rework by the original Contractor at R0 (11.4, 11.7); only R0.00 is accepted."""


class CloseProblem(DomainModel):
    item: CloseItem
    reason: CloseReason
    message: str


class CloseFailure(DomainModel):
    """One Incident of a refused close, with every failing item."""

    incident_id: UUID
    problems: tuple[CloseProblem, ...]


class WorkOrderCloseRejected(ValueError):
    """The close was refused; the Work_Order stays open and nothing changed (10.4, 10.9)."""

    def __init__(self, errors: Sequence[FieldError] = (), failures: Sequence[CloseFailure] = ()) -> None:
        if not errors and not failures:
            raise ValueError("a rejected close needs at least one error or failing Incident")
        self.errors = tuple(errors)
        self.failures = tuple(failures)
        parts = [f"{e.field}: {e.message}" for e in self.errors]
        parts += [f"Incident {f.incident_id}: " + "; ".join(p.message for p in f.problems) for f in self.failures]
        super().__init__("; ".join(parts))


# --- Repair record input ------------------------------------------------------------------------

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT_LENGTH)]


def _field_error(message: str, **context: Any) -> PydanticCustomError:
    return PydanticCustomError("repair_field", message, context or None)


class MaterialIn(BaseModel):
    """A material used for the repair."""

    model_config = ConfigDict(extra="forbid")

    name: _Text
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=3, allow_inf_nan=False)
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)] | None = None


class RepairRecordIn(BaseModel):
    """``PUT /work-orders/{id}/incidents/{incident_id}/repair-record`` body (10.3)."""

    model_config = ConfigDict(extra="forbid")

    arrived_at: AwareDatetime
    repair_method: str = Field(description="One of the approved repair methods (10.5)")
    materials: list[MaterialIn]
    area_m2: Decimal = Field(allow_inf_nan=False, description="Area repaired, 0.01 to 1,000.00 square metres")
    crew: list[_Text] = Field(description="Names of the crew members")
    before_photo: PhotoIn | None = None
    after_photo: PhotoIn | None = None
    recorded_at: AwareDatetime | None = Field(None, description="When the record was made on the device")

    @field_validator("repair_method")
    @classmethod
    def _approved(cls, value: str) -> str:
        if value not in {m.value for m in RepairMethod}:
            raise _field_error(METHOD_NOT_APPROVED, method=value, approved=APPROVED_METHODS)
        return value

    @field_validator("materials")
    @classmethod
    def _materials(cls, value: list[MaterialIn]) -> list[MaterialIn]:
        if not 1 <= len(value) <= MAX_MATERIALS:
            raise _field_error("Record 1 to {limit} materials; {count} were recorded.", limit=MAX_MATERIALS, count=len(value))
        return value

    @field_validator("crew")
    @classmethod
    def _crew(cls, value: list[str]) -> list[str]:
        if not 1 <= len(value) <= MAX_CREW:
            raise _field_error("Record 1 to {limit} crew members; {count} were recorded.", limit=MAX_CREW, count=len(value))
        return value

    @field_validator("area_m2")
    @classmethod
    def _area(cls, value: Decimal) -> Decimal:
        if not MIN_AREA_M2 <= value <= MAX_AREA_M2 or value != value.quantize(_CENT):
            raise _field_error(
                "The area repaired must be 0.01 to 1,000.00 square metres, to 2 decimal places; it is {area}.",
                area=str(value),
            )
        return value.quantize(_CENT)


@dataclass(frozen=True, slots=True)
class Material:
    name: str
    quantity: Decimal | None = None
    unit: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {"name": self.name, "quantity": None if self.quantity is None else str(self.quantity), "unit": self.unit}


@dataclass(frozen=True, slots=True)
class ValidatedRepairRecord:
    arrived_at: datetime
    repair_method: RepairMethod
    materials: tuple[Material, ...]
    area_m2: Decimal
    crew: tuple[str, ...]
    before_photo: CapturedPhoto | None
    after_photo: CapturedPhoto | None
    recorded_at: datetime | None

    def photos(self) -> dict[RepairEvidenceKind, CapturedPhoto]:
        found = {RepairEvidenceKind.BEFORE: self.before_photo, RepairEvidenceKind.AFTER: self.after_photo}
        return {kind: photo for kind, photo in found.items() if photo is not None}

    @property
    def digest(self) -> bytes:
        """SHA-256 of the record content; equal for a re-sent identical record."""
        content = {
            "arrived_at": self.arrived_at.isoformat(),
            "repair_method": self.repair_method.value,
            "materials": [m.as_json() for m in self.materials],
            "area_m2": str(self.area_m2),
            "crew": list(self.crew),
            "recorded_at": None if self.recorded_at is None else self.recorded_at.isoformat(),
            "photos": {kind.value: photo.sha256.hex() for kind, photo in self.photos().items()},
        }
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).digest()


def validate_repair_record(payload: Any) -> ValidatedRepairRecord:
    """The validated record, or :class:`RepairRecordRejected` naming each failing field."""
    if not isinstance(payload, Mapping):
        raise RepairRecordRejected([FieldError(field="body", message="The repair record must be a JSON object.")])
    try:
        model = RepairRecordIn.model_validate(payload)
    except ValidationError as exc:
        raise RepairRecordRejected(
            [FieldError(field=field_path(tuple(e["loc"])), message=e["msg"]) for e in exc.errors()]
        ) from exc
    return ValidatedRepairRecord(
        arrived_at=to_sast(model.arrived_at),
        repair_method=RepairMethod(model.repair_method),
        materials=tuple(Material(m.name, m.quantity, m.unit) for m in model.materials),
        area_m2=model.area_m2,
        crew=tuple(model.crew),
        before_photo=None if model.before_photo is None else model.before_photo.photo,
        after_photo=None if model.after_photo is None else model.after_photo.photo,
        recorded_at=None if model.recorded_at is None else to_sast(model.recorded_at),
    )


# --- Stored repair records ----------------------------------------------------------------------


class EvidencePhoto(DomainModel):
    kind: RepairEvidenceKind
    captured_at: datetime
    longitude: float
    latitude: float
    distance_m: float
    """Geodesic distance from the Incident location, in metres."""
    sha256: str
    byte_size: int
    storage_key: str


class MaterialOut(DomainModel):
    name: str
    quantity: Decimal | None = None
    unit: str | None = None


class RepairRecord(DomainModel):
    """The stored repair record of one Incident on a Work_Order."""

    work_order_id: UUID
    incident_id: UUID
    arrived_at: datetime
    repair_method: RepairMethod
    materials: tuple[MaterialOut, ...]
    area_m2: Decimal
    crew: tuple[str, ...]
    recorded_at: datetime | None
    synced_at: datetime
    synced_by: str
    before_photo: EvidencePhoto | None
    after_photo: EvidencePhoto | None
    evidence_problems: tuple[CloseProblem, ...]
    """What a close would report about this record's Repair_Evidence (10.4)."""


@dataclass(frozen=True, slots=True)
class _StoredRecord:
    record: RepairRecord
    digest: bytes


_RECORDS = text(
    """
    SELECT work_order_id, incident_id, arrived_at, repair_method, materials, area_m2, crew, recorded_at,
           record_digest, synced_at, synced_by
    FROM repair_record
    WHERE work_order_id = :work_order_id AND (CAST(:incident_id AS uuid) IS NULL OR incident_id = :incident_id)
    """
)
_PHOTOS = text(
    """
    SELECT p.incident_id, p.kind, p.storage_key, p.byte_size, p.sha256, p.captured_at,
           ST_X(p.location) AS longitude, ST_Y(p.location) AS latitude,
           ST_Distance(p.location::geography, i.location::geography) AS distance_m
    FROM repair_evidence_photo p JOIN incident i ON i.id = p.incident_id
    WHERE p.work_order_id = :work_order_id AND (CAST(:incident_id AS uuid) IS NULL OR p.incident_id = :incident_id)
    """
)


def evidence_problems(before: EvidencePhoto | None, after: EvidencePhoto | None) -> list[CloseProblem]:
    """The Repair_Evidence problems of one Incident (10.4)."""
    problems: list[CloseProblem] = []
    for item, photo, label in ((CloseItem.BEFORE_PHOTO, before, "before"), (CloseItem.AFTER_PHOTO, after, "after")):
        if photo is None:
            problems.append(
                CloseProblem(
                    item=item,
                    reason=CloseReason.MISSING,
                    message=f"The {label} photo taken with the in-app camera is missing",
                )
            )
        elif photo.distance_m > MAX_EVIDENCE_DISTANCE_M:
            problems.append(
                CloseProblem(
                    item=item,
                    reason=CloseReason.TOO_FAR,
                    message=(
                        f"The {label} photo was taken {photo.distance_m:.1f} m from the Incident;"
                        f" at most {MAX_EVIDENCE_DISTANCE_M:.0f} m is allowed"
                    ),
                )
            )
    if before is not None and after is not None and after.captured_at < before.captured_at:
        problems.append(
            CloseProblem(
                item=CloseItem.AFTER_PHOTO,
                reason=CloseReason.OUT_OF_ORDER,
                message=(
                    f"The after photo timestamp {after.captured_at.isoformat()} is earlier than the before photo"
                    f" timestamp {before.captured_at.isoformat()}"
                ),
            )
        )
    return problems


def load_repair_records(
    connection: Connection, work_order_id: UUID, incident_id: UUID | None = None
) -> dict[UUID, RepairRecord]:
    """The stored repair records of a Work_Order (or of one of its Incidents), by Incident."""
    return {k: v.record for k, v in _load_records(connection, work_order_id, incident_id).items()}


def _load_records(
    connection: Connection, work_order_id: UUID, incident_id: UUID | None = None
) -> dict[UUID, _StoredRecord]:
    params = {"work_order_id": work_order_id, "incident_id": incident_id}
    photos: dict[UUID, dict[RepairEvidenceKind, EvidencePhoto]] = {}
    for row in connection.execute(_PHOTOS, params):
        kind = RepairEvidenceKind(row.kind)
        photos.setdefault(row.incident_id, {})[kind] = EvidencePhoto(
            kind=kind,
            captured_at=to_sast(row.captured_at),
            longitude=row.longitude,
            latitude=row.latitude,
            distance_m=float(row.distance_m),
            sha256=bytes(row.sha256).hex(),
            byte_size=row.byte_size,
            storage_key=row.storage_key,
        )
    records: dict[UUID, _StoredRecord] = {}
    for row in connection.execute(_RECORDS, params):
        evidence = photos.get(row.incident_id, {})
        before, after = evidence.get(RepairEvidenceKind.BEFORE), evidence.get(RepairEvidenceKind.AFTER)
        record = RepairRecord(
            work_order_id=row.work_order_id,
            incident_id=row.incident_id,
            arrived_at=to_sast(row.arrived_at),
            repair_method=RepairMethod(row.repair_method),
            materials=tuple(MaterialOut.model_validate(m) for m in row.materials),
            area_m2=row.area_m2,
            crew=tuple(row.crew),
            recorded_at=None if row.recorded_at is None else to_sast(row.recorded_at),
            synced_at=to_sast(row.synced_at),
            synced_by=row.synced_by,
            before_photo=before,
            after_photo=after,
            evidence_problems=tuple(evidence_problems(before, after)),
        )
        records[row.incident_id] = _StoredRecord(record, bytes(row.record_digest))
    return records


def _record_summary(record: RepairRecord) -> dict[str, Any]:
    """Audit_Log view of a stored record."""
    return {
        "arrived_at": record.arrived_at,
        "repair_method": record.repair_method,
        "materials": [m.model_dump() for m in record.materials],
        "area_m2": record.area_m2,
        "crew": list(record.crew),
        "recorded_at": record.recorded_at,
        "photos": {
            p.kind.value: {"storage_key": p.storage_key, "sha256": p.sha256, "captured_at": p.captured_at}
            for p in (record.before_photo, record.after_photo)
            if p is not None
        },
    }


# --- Close input and checks ---------------------------------------------------------------------


class RepairCostIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_id: UUID
    repair_cost: Decimal | None = Field(None, allow_inf_nan=False, description="Repair cost in Rand")


class CloseRequest(BaseModel):
    """``POST /work-orders/{id}/close`` body: the repair cost of every Incident (10.7, 10.9)."""

    model_config = ConfigDict(extra="forbid")

    repair_costs: list[RepairCostIn] = Field(default_factory=list)


def cost_problems(cost: Decimal | None) -> list[CloseProblem]:
    """The repair cost problems of one Incident (10.9)."""
    if cost is None:
        return [CloseProblem(item=CloseItem.REPAIR_COST, reason=CloseReason.MISSING, message="The repair cost is missing")]
    try:
        in_range = cost.is_finite() and MIN_REPAIR_COST <= cost <= MAX_REPAIR_COST and cost == cost.quantize(_CENT)
    except InvalidOperation:
        in_range = False
    if in_range:
        return []
    return [
        CloseProblem(
            item=CloseItem.REPAIR_COST,
            reason=CloseReason.OUT_OF_RANGE,
            message=f"The repair cost R{cost} is outside R0.00 to R9,999,999.99 or not in Rand and cents",
        )
    ]


def close_problems(
    status: IncidentStatus | None, record: RepairRecord | None, cost: Decimal | None, *, rework: bool = False
) -> list[CloseProblem]:
    """Every reason one Incident stops its Work_Order closing (10.4, 10.9).

    ``rework``: the Incident has an open rework at R0 (11.4, 11.7), so its cost must be R0.00.
    """
    problems: list[CloseProblem] = []
    if status is not IncidentStatus.SCHEDULED:
        shown = "unknown" if status is None else status.value
        problems.append(
            CloseProblem(
                item=CloseItem.INCIDENT_STATUS,
                reason=CloseReason.NOT_SCHEDULED,
                message=f'The Incident is "{shown}"; only a scheduled Incident can be repaired',
            )
        )
    if record is None:
        problems.append(
            CloseProblem(
                item=CloseItem.REPAIR_RECORD,
                reason=CloseReason.MISSING,
                message="No repair record has been synchronised for the Incident",
            )
        )
        problems += evidence_problems(None, None)
    else:
        problems += record.evidence_problems
    cost_failures = cost_problems(cost)
    problems += cost_failures
    if rework and not cost_failures and cost is not None and cost != 0:
        problems.append(
            CloseProblem(
                item=CloseItem.REPAIR_COST,
                reason=CloseReason.REWORK_AT_R0,
                message=f"The Incident is reworked by the original Contractor at R0; its repair cost R{cost} must be R0.00",
            )
        )
    return problems


def close_request_errors(request: CloseRequest, incident_ids: Sequence[UUID]) -> list[FieldError]:
    """Request-level errors: Incidents not on the Work_Order or named more than once."""
    on_order = set(incident_ids)
    counts = Counter(line.incident_id for line in request.repair_costs)
    errors: list[FieldError] = []
    reported: set[UUID] = set()
    for index, line in enumerate(request.repair_costs):
        field = f"repair_costs[{index}].incident_id"
        if line.incident_id not in on_order:
            errors.append(FieldError(field=field, message=f"Incident {line.incident_id} is not on the Work_Order"))
        elif counts[line.incident_id] > 1 and line.incident_id not in reported:
            reported.add(line.incident_id)
            errors.append(FieldError(field=field, message=f"Incident {line.incident_id} has more than one repair cost"))
    return errors


# --- Planned closure input ----------------------------------------------------------------------


class PlannedClosureIn(BaseModel):
    """``POST /work-orders/{id}/planned-closures`` body (10.11). Presence is checked by
    :func:`validate_planned_closure` so every missing field is reported."""

    model_config = ConfigDict(extra="forbid")

    road_segment_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None


@dataclass(frozen=True, slots=True)
class ValidatedClosure:
    road_segment_id: str
    starts_at: datetime
    ends_at: datetime


def validate_planned_closure(request: PlannedClosureIn) -> ValidatedClosure:
    """The closure, or :class:`PlannedClosureRejected` naming each failing field (26.10)."""
    errors: list[FieldError] = []
    if not request.road_segment_id:
        errors.append(FieldError(field="road_segment_id", message="Select the Road_Segment to close"))
    if request.starts_at is None:
        errors.append(FieldError(field="starts_at", message="Enter the start time of the closure"))
    if request.ends_at is None:
        errors.append(FieldError(field="ends_at", message="Enter the end time of the closure"))
    if request.starts_at is not None and request.ends_at is not None and request.ends_at <= request.starts_at:
        errors.append(FieldError(field="ends_at", message="The end time must be later than the start time"))
    if errors:
        raise PlannedClosureRejected(errors)
    assert request.road_segment_id and request.starts_at is not None and request.ends_at is not None
    return ValidatedClosure(request.road_segment_id, to_sast(request.starts_at), to_sast(request.ends_at))


class PlannedClosure(DomainModel):
    closure_id: UUID
    work_order_id: UUID
    road_segment_id: str
    starts_at: datetime
    ends_at: datetime
    recorded_at: datetime
    recorded_by: str


# --- Close result -------------------------------------------------------------------------------


class ClosedLine(DomainModel):
    incident_id: UUID
    repair_cost: Decimal
    repair_method: RepairMethod
    area_m2: Decimal
    follow_up_incident_id: UUID | None = None


class ClosedWorkOrder(DomainModel):
    work_order: WorkOrder
    lines: tuple[ClosedLine, ...]


# --- SQL ----------------------------------------------------------------------------------------

_LOCK_INCIDENTS = text(
    "SELECT i.id, i.status, i.severity, i.authority_id, i.province_id, i.municipality_id, i.settlement_area_id,"
    " EXISTS (SELECT 1 FROM rework_assignment r WHERE r.incident_id = i.id AND r.completed_work_order_id IS NULL)"
    " AS rework FROM incident i WHERE i.id = ANY(CAST(:ids AS uuid[])) ORDER BY i.id FOR UPDATE OF i"
)
_UPSERT_RECORD = text(
    """
    INSERT INTO repair_record (work_order_id, incident_id, arrived_at, repair_method, materials, area_m2, crew,
                               recorded_at, record_digest, synced_at, synced_by)
    VALUES (:work_order_id, :incident_id, :arrived_at, :repair_method, CAST(:materials AS jsonb), :area_m2,
            CAST(:crew AS jsonb), :recorded_at, :record_digest, :synced_at, :synced_by)
    ON CONFLICT (work_order_id, incident_id) DO UPDATE SET
        arrived_at = EXCLUDED.arrived_at, repair_method = EXCLUDED.repair_method, materials = EXCLUDED.materials,
        area_m2 = EXCLUDED.area_m2, crew = EXCLUDED.crew, recorded_at = EXCLUDED.recorded_at,
        record_digest = EXCLUDED.record_digest, synced_at = EXCLUDED.synced_at, synced_by = EXCLUDED.synced_by
    """
)
_DELETE_PHOTOS = text("DELETE FROM repair_evidence_photo WHERE work_order_id = :work_order_id AND incident_id = :incident_id")
_INSERT_PHOTO = text(
    """
    INSERT INTO repair_evidence_photo (work_order_id, incident_id, kind, storage_key, content_type, byte_size, sha256,
                                       captured_at, location)
    VALUES (:work_order_id, :incident_id, :kind, :storage_key, :content_type, :byte_size, :sha256, :captured_at,
            ST_SetSRID(ST_MakePoint(:longitude, :latitude), 4326))
    """
)
_SET_COST = text(
    "UPDATE work_order_line SET repair_cost = :cost WHERE work_order_id = :work_order_id AND incident_id = :incident_id"
)
_REPAIR = text(
    f"UPDATE incident SET status = {_literal(IncidentStatus.REPAIRED.value)}, updated_at = :now"
    " WHERE id = ANY(CAST(:ids AS uuid[]))"
)
_CLOSE_ORDER = text(
    "UPDATE work_order SET status = :status, closed_at = :now, closed_by = :actor WHERE id = :id"
)
_INSERT_FOLLOW_UP = text(
    f"""
    INSERT INTO incident (id, status, severity, location, authority_id, road_segment_id, created_at, updated_at,
                          verified_at, routed_at, assigned_at, follow_up_of_incident_id)
    SELECT :id, {_literal(IncidentStatus.ASSIGNED.value)}, severity, location, authority_id, road_segment_id,
           :now, :now, :now, :now, :now, id
    FROM incident WHERE id = :original_id
    RETURNING severity, authority_id, road_segment_id, ST_X(location) AS longitude, ST_Y(location) AS latitude
    """
)
_INSERT_ASSIGNMENT = text(
    """
    INSERT INTO incident_assignment (incident_id, authority_id, method, road_segment_id, assigned_at, assigned_by)
    VALUES (:incident_id, :authority_id, :method, :road_segment_id, :now, :actor)
    """
)
_CLOSURE_IDS = text("SELECT id FROM planned_closure WHERE work_order_id = :id ORDER BY recorded_at, id")
_ROAD_SEGMENT = text(
    """
    SELECT s.owner_authority_id,
           EXISTS (SELECT 1 FROM work_order_line l JOIN incident i ON i.id = l.incident_id
                   WHERE l.work_order_id = :work_order_id AND i.road_segment_id = s.id) AS on_order
    FROM road_segment s WHERE s.id = :id
    """
)
_INSERT_CLOSURE = text(
    """
    INSERT INTO planned_closure (id, work_order_id, road_segment_id, starts_at, ends_at, recorded_at, recorded_by)
    VALUES (:id, :work_order_id, :road_segment_id, :starts_at, :ends_at, :now, :actor)
    """
)


def _severity(value: str | None) -> Severity | None:
    return None if value is None else Severity(value)


def evidence_key(work_order_id: UUID, incident_id: UUID, kind: RepairEvidenceKind) -> str:
    """A new object-storage key for one synced evidence photo."""
    return f"work-orders/{work_order_id}/{incident_id}/{uuid4()}-{kind.value}.jpg"


# --- Service ------------------------------------------------------------------------------------


class WorkOrderClosingService:
    """Repair records, Work_Order closure with cold-mix follow-ups, and planned closures."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        photos: PhotoStore | None = None,
        publisher: StatusChangePublisher | None = None,
        work_order_events: WorkOrderEventPublisher | None = None,
        on_incident_created: Callable[[UUID], object] | None = None,
    ) -> None:
        self._factory = factory
        self._access = access
        self.photos: PhotoStore = photos if photos is not None else InMemoryPhotoStore()
        self.publisher: StatusChangePublisher = publisher if publisher is not None else InMemoryStatusChangeBus()
        self.work_order_events: WorkOrderEventPublisher = (
            work_order_events if work_order_events is not None else InMemoryWorkOrderEventBus()
        )
        self._on_incident_created = on_incident_created

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    # -- access ----------------------------------------------------------------------------------

    def _authorized_order(self, principal: Principal, permission: Permission, work_order_id: UUID) -> WorkOrder:
        """Check the role permission, load the Work_Order and authorise it (no lock)."""
        self._access.require(principal, permission, ResourceRef(WORK_ORDER_RECORD_TYPE, str(work_order_id)))
        with self._factory() as session:
            order = load_work_order(session.connection(), work_order_id)
        if order is None:
            raise WorkOrderNotFound(f"No Work_Order has identifier {work_order_id}")
        scope = ResourceScope(authority_id=order.authority_id, contractor_id=order.contractor_id)
        self._access.authorize(principal, permission, ResourceRef(WORK_ORDER_RECORD_TYPE, str(work_order_id), scope))
        return order

    @staticmethod
    def _lock_open(connection: Connection, work_order_id: UUID) -> WorkOrder:
        order = load_work_order(connection, work_order_id, for_update=True)
        if order is None:  # pragma: no cover - Work_Orders are never deleted
            raise WorkOrderNotFound(f"No Work_Order has identifier {work_order_id}")
        if order.status is not WorkOrderStatus.OPEN:
            raise WorkOrderNotOpen(f"Work_Order {work_order_id} is closed; it can no longer be changed")
        return order

    # -- repair records (10.3, 10.5) -------------------------------------------------------------

    def record_repair(self, principal: Principal, work_order_id: UUID, incident_id: UUID, payload: Any) -> RepairRecord:
        """Store or replace the repair record of an Incident on an open Work_Order.

        Raises ``AccessDenied``, :class:`WorkOrderNotFound`, :class:`IncidentNotOnWorkOrder`,
        :class:`RepairRecordRejected`, :class:`WorkOrderNotOpen` or ``AuditWriteError``.
        """
        order = self._authorized_order(principal, RECORD_PERMISSION, work_order_id)
        if incident_id not in order.incident_ids:
            raise IncidentNotOnWorkOrder(f"Incident {incident_id} is not on Work_Order {work_order_id}")
        record = validate_repair_record(payload)
        if order.status is not WorkOrderStatus.OPEN:
            raise WorkOrderNotOpen(f"Work_Order {work_order_id} is closed; it can no longer be changed")
        digest = record.digest
        with self._factory() as session:
            existing = _load_records(session.connection(), work_order_id, incident_id).get(incident_id)
        if existing is not None and existing.digest == digest:
            return existing.record  # a retried sync of the stored record

        keys = {kind: evidence_key(work_order_id, incident_id, kind) for kind in record.photos()}
        stored: list[str] = []
        result: RepairRecord | None = None
        try:
            for kind, photo in record.photos().items():
                self.photos.put(keys[kind], photo.content, photo.content_type)
                stored.append(keys[kind])
            result = self._store_record(principal, work_order_id, incident_id, record, digest, keys)
        finally:
            if result is None:
                self._discard(stored)
        return result

    def _store_record(
        self,
        principal: Principal,
        work_order_id: UUID,
        incident_id: UUID,
        record: ValidatedRepairRecord,
        digest: bytes,
        keys: Mapping[RepairEvidenceKind, str],
    ) -> RepairRecord:
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            now = self.audit.clock.now()
            self._lock_open(connection, work_order_id)
            previous = _load_records(connection, work_order_id, incident_id).get(incident_id)
            connection.execute(
                _UPSERT_RECORD,
                {
                    "work_order_id": work_order_id,
                    "incident_id": incident_id,
                    "arrived_at": record.arrived_at,
                    "repair_method": record.repair_method.value,
                    "materials": json.dumps([m.as_json() for m in record.materials]),
                    "area_m2": record.area_m2,
                    "crew": json.dumps(list(record.crew)),
                    "recorded_at": record.recorded_at,
                    "record_digest": digest,
                    "synced_at": now,
                    "synced_by": principal.subject,
                },
            )
            connection.execute(_DELETE_PHOTOS, {"work_order_id": work_order_id, "incident_id": incident_id})
            for kind, photo in record.photos().items():
                connection.execute(
                    _INSERT_PHOTO,
                    {
                        "work_order_id": work_order_id,
                        "incident_id": incident_id,
                        "kind": kind.value,
                        "storage_key": keys[kind],
                        "content_type": photo.content_type,
                        "byte_size": len(photo.content),
                        "sha256": photo.sha256,
                        "captured_at": photo.metadata.captured_at,
                        "longitude": photo.metadata.longitude,
                        "latitude": photo.metadata.latitude,
                    },
                )
            saved = _load_records(connection, work_order_id, incident_id)[incident_id].record
            new_value = {"work_order_id": work_order_id, "incident_id": incident_id, **_record_summary(saved)}
            new_value["evidence_problems"] = [p.message for p in saved.evidence_problems]
            tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CREATE if previous is None else AuditActionType.CHANGE,
                    record_type=REPAIR_RECORD_RECORD_TYPE,
                    record_id=f"{work_order_id}:{incident_id}",
                    previous_value=None if previous is None else _record_summary(previous.record),
                    new_value=new_value,
                )
            )
        return saved

    def repair_records(self, principal: Principal, work_order_id: UUID) -> list[RepairRecord]:
        """The stored repair records of a Work_Order in Work_Order order (``work_order:read``)."""
        order = self._authorized_order(principal, READ_PERMISSION, work_order_id)
        with self._factory() as session:
            records = load_repair_records(session.connection(), work_order_id)
        return [records[i] for i in order.incident_ids if i in records]

    def _discard(self, keys: Sequence[str]) -> None:
        for key in keys:
            try:
                self.photos.delete(key)
            except Exception:
                logger.warning("could not remove unreferenced evidence photo %s", key, exc_info=True)

    # -- closing (10.4, 10.6, 10.7, 10.9) --------------------------------------------------------

    def close_work_order(self, principal: Principal, work_order_id: UUID, request: CloseRequest) -> ClosedWorkOrder:
        """Close the Work_Order and set its Incidents ``repaired``, or refuse it unchanged.

        Raises ``AccessDenied``, :class:`WorkOrderNotFound`, :class:`WorkOrderNotOpen`,
        :class:`WorkOrderCloseRejected` or ``AuditWriteError``.
        """
        self._authorized_order(principal, UPDATE_PERMISSION, work_order_id)
        status_events: list[IncidentStatusChanged] = []
        follow_ups: list[UUID] = []
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            now = self.audit.clock.now()
            order = self._lock_open(connection, work_order_id)
            errors = close_request_errors(request, order.incident_ids)
            costs = {line.incident_id: line.repair_cost for line in request.repair_costs}
            incidents = {
                row.id: row for row in connection.execute(_LOCK_INCIDENTS, {"ids": list(order.incident_ids)})
            }
            records = load_repair_records(connection, work_order_id)
            failures: list[CloseFailure] = []
            for incident_id in order.incident_ids:
                row = incidents.get(incident_id)
                status = None if row is None else IncidentStatus(row.status)
                problems = close_problems(
                    status, records.get(incident_id), costs.get(incident_id), rework=row is not None and row.rework
                )
                if problems:
                    failures.append(CloseFailure(incident_id=incident_id, problems=tuple(problems)))
            if errors or failures:
                raise WorkOrderCloseRejected(errors, failures)

            lines: list[ClosedLine] = []
            for incident_id in order.incident_ids:
                cost = costs[incident_id]
                assert cost is not None
                cost = cost.quantize(Decimal("0.01"))
                record = records[incident_id]
                connection.execute(
                    _SET_COST, {"cost": cost, "work_order_id": work_order_id, "incident_id": incident_id}
                )
                follow_up = None
                if record.repair_method.is_temporary:
                    follow_up = self._create_follow_up(tx, connection, order, incident_id, record, now)
                    follow_ups.append(follow_up)
                lines.append(
                    ClosedLine(
                        incident_id=incident_id,
                        repair_cost=cost,
                        repair_method=record.repair_method,
                        area_m2=record.area_m2,
                        follow_up_incident_id=follow_up,
                    )
                )
            connection.execute(_REPAIR, {"ids": list(order.incident_ids), "now": now})
            connection.execute(
                _CLOSE_ORDER,
                {"status": WorkOrderStatus.CLOSED.value, "now": now, "actor": principal.subject, "id": work_order_id},
            )
            total = sum((line.repair_cost for line in lines), Decimal("0.00"))
            order_entry = tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CHANGE,
                    record_type=WORK_ORDER_RECORD_TYPE,
                    record_id=str(work_order_id),
                    previous_value={"status": WorkOrderStatus.OPEN},
                    new_value={
                        "status": WorkOrderStatus.CLOSED,
                        "closed_at": now,
                        "closed_by": principal.subject,
                        "repair_costs": {str(line.incident_id): line.repair_cost for line in lines},
                        "total_cost": total,
                        "follow_up_incident_ids": [str(i) for i in follow_ups],
                    },
                )
            )
            for line in lines:
                row = incidents[line.incident_id]
                entry = tx.record(
                    AuditRecord(
                        actor=principal.subject,
                        action_type=AuditActionType.CHANGE,
                        record_type=INCIDENT_RECORD_TYPE,
                        record_id=str(line.incident_id),
                        previous_value={"status": row.status},
                        new_value={
                            "status": IncidentStatus.REPAIRED,
                            "work_order_id": work_order_id,
                            "cause": StatusChangeCause.WORK_ORDER_CLOSED,
                            "repair_cost": line.repair_cost,
                            "repair_method": line.repair_method,
                            "area_m2": line.area_m2,
                            "follow_up_incident_id": line.follow_up_incident_id,
                        },
                    )
                )
                status_events.append(
                    IncidentStatusChanged(
                        incident_id=line.incident_id,
                        previous_status=IncidentStatus(row.status),
                        new_status=IncidentStatus.REPAIRED,
                        changed_at=entry.occurred_at,
                        actor=principal.subject,
                        cause=StatusChangeCause.WORK_ORDER_CLOSED,
                        audit_entry_id=entry.id,
                        authority_id=row.authority_id,
                        severity=_severity(row.severity),
                        work_order_id=work_order_id,
                    )
                )
            closure_ids = tuple(connection.execute(_CLOSURE_IDS, {"id": work_order_id}).scalars())
            closed = load_work_order(connection, work_order_id)
            assert closed is not None
        closed_event = self._closed_event(closed, order_entry, lines, incidents, closure_ids)
        for event in status_events:
            self._publish_status(event)
        self._publish(closed_event)
        for incident_id in follow_ups:
            self._incident_created(incident_id)
        return ClosedWorkOrder(work_order=closed, lines=tuple(lines))

    def _create_follow_up(
        self,
        tx: AuditedTransaction,
        connection: Connection,
        order: WorkOrder,
        original_id: UUID,
        record: RepairRecord,
        now: datetime,
    ) -> UUID:
        """A follow-up Incident for permanent repair of a cold-mix repair (10.6)."""
        follow_up = uuid4()
        row = connection.execute(_INSERT_FOLLOW_UP, {"id": follow_up, "original_id": original_id, "now": now}).one()
        connection.execute(
            _INSERT_ASSIGNMENT,
            {
                "incident_id": follow_up,
                "authority_id": row.authority_id,
                "method": AssignmentMethod.COLD_MIX_FOLLOW_UP.value,
                "road_segment_id": row.road_segment_id,
                "now": now,
                "actor": WORK_ORDER_SERVICE_ACTOR,
            },
        )
        snapshot = snapshot_incident(connection, follow_up, onboarded_at=now)
        tx.record(
            AuditRecord(
                actor=WORK_ORDER_SERVICE_ACTOR,
                action_type=AuditActionType.CREATE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(follow_up),
                new_value={
                    "status": IncidentStatus.ASSIGNED,
                    "severity": row.severity,
                    "authority_id": row.authority_id,
                    "road_segment_id": row.road_segment_id,
                    "location": {"longitude": row.longitude, "latitude": row.latitude},
                    "follow_up_of_incident_id": original_id,
                    "work_order_id": order.work_order_id,
                    "repair_method": record.repair_method,
                    "method": AssignmentMethod.COLD_MIX_FOLLOW_UP,
                    "verified_at": now,
                    "assigned_at": now,
                    "config_version": None if snapshot is None else snapshot.version,
                },
            )
        )
        return follow_up

    @staticmethod
    def _closed_event(
        order: WorkOrder,
        entry: AuditEntry,
        lines: Sequence[ClosedLine],
        incidents: Mapping[UUID, Row[Any]],
        closure_ids: tuple[UUID, ...],
    ) -> WorkOrderClosed:
        assert order.closed_by is not None
        return WorkOrderClosed(
            work_order_id=order.work_order_id,
            authority_id=order.authority_id,
            contractor_id=order.contractor_id,
            in_house=order.in_house,
            closed_at=entry.occurred_at,
            closed_by=order.closed_by,
            audit_entry_id=entry.id,
            config_version=order.config.version,
            lines=tuple(
                WorkOrderClosedLine(
                    incident_id=line.incident_id,
                    severity=_severity(incidents[line.incident_id].severity),
                    repair_method=line.repair_method,
                    area_m2=line.area_m2,
                    repair_cost=line.repair_cost,
                    province_id=incidents[line.incident_id].province_id,
                    municipality_id=incidents[line.incident_id].municipality_id,
                    settlement_area_id=incidents[line.incident_id].settlement_area_id,
                    follow_up_incident_id=line.follow_up_incident_id,
                )
                for line in lines
            ),
            planned_closure_ids=closure_ids,
        )

    # -- planned closures (10.11, 26.10) ---------------------------------------------------------

    def record_planned_closure(
        self, principal: Principal, work_order_id: UUID, request: PlannedClosureIn
    ) -> PlannedClosure:
        """Record a planned lane or road closure on an open Work_Order.

        Raises ``AccessDenied``, :class:`WorkOrderNotFound`, :class:`PlannedClosureRejected`,
        :class:`WorkOrderNotOpen` or ``AuditWriteError``.
        """
        self._authorized_order(principal, UPDATE_PERMISSION, work_order_id)
        closure = validate_planned_closure(request)
        closure_id = uuid4()
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            now = self.audit.clock.now()
            order = self._lock_open(connection, work_order_id)
            segment = connection.execute(
                _ROAD_SEGMENT, {"id": closure.road_segment_id, "work_order_id": work_order_id}
            ).one_or_none()
            if segment is None:
                raise PlannedClosureRejected(
                    [FieldError(field="road_segment_id", message=f"No Road_Segment has identifier {closure.road_segment_id}")]
                )
            if segment.owner_authority_id != order.authority_id and not segment.on_order:
                raise PlannedClosureRejected(
                    [
                        FieldError(
                            field="road_segment_id",
                            message="The Road_Segment is not owned by the Work_Order's Authority"
                            " and carries none of its Incidents",
                        )
                    ]
                )
            connection.execute(
                _INSERT_CLOSURE,
                {
                    "id": closure_id,
                    "work_order_id": work_order_id,
                    "road_segment_id": closure.road_segment_id,
                    "starts_at": closure.starts_at,
                    "ends_at": closure.ends_at,
                    "now": now,
                    "actor": principal.subject,
                },
            )
            entry = tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CREATE,
                    record_type=PLANNED_CLOSURE_RECORD_TYPE,
                    record_id=str(closure_id),
                    new_value={
                        "work_order_id": work_order_id,
                        "road_segment_id": closure.road_segment_id,
                        "starts_at": closure.starts_at,
                        "ends_at": closure.ends_at,
                    },
                )
            )
        self._publish(
            PlannedClosureRecorded(
                closure_id=closure_id,
                work_order_id=work_order_id,
                authority_id=order.authority_id,
                road_segment_id=closure.road_segment_id,
                starts_at=closure.starts_at,
                ends_at=closure.ends_at,
                recorded_at=entry.occurred_at,
                recorded_by=principal.subject,
                audit_entry_id=entry.id,
            )
        )
        return PlannedClosure(
            closure_id=closure_id,
            work_order_id=work_order_id,
            road_segment_id=closure.road_segment_id,
            starts_at=closure.starts_at,
            ends_at=closure.ends_at,
            recorded_at=now,
            recorded_by=principal.subject,
        )

    # -- after commit ----------------------------------------------------------------------------

    def _publish_status(self, event: IncidentStatusChanged) -> None:
        try:
            self.publisher.publish(event)
        except Exception:
            logger.exception("could not publish status change %s of Incident %s", event.event_id, event.incident_id)

    def _publish(self, event: WorkOrderEvent) -> None:
        try:
            self.work_order_events.publish(event)
        except Exception:
            logger.exception("could not publish Work_Order event %s of %s", event.event_id, event.work_order_id)

    def _incident_created(self, incident_id: UUID) -> None:
        if self._on_incident_created is None:
            return
        try:
            self._on_incident_created(incident_id)
        except Exception:  # the geographic assignment sweep picks the Incident up anyway
            logger.warning("on_incident_created failed for follow-up Incident %s", incident_id, exc_info=True)


__all__ = [
    "MAX_AREA_M2",
    "MAX_EVIDENCE_DISTANCE_M",
    "MAX_REPAIR_COST",
    "MIN_AREA_M2",
    "MIN_REPAIR_COST",
    "PLANNED_CLOSURE_RECORD_TYPE",
    "REPAIR_RECORD_RECORD_TYPE",
    "WORK_ORDER_SERVICE_ACTOR",
    "CloseFailure",
    "CloseItem",
    "CloseProblem",
    "CloseReason",
    "CloseRequest",
    "ClosedLine",
    "ClosedWorkOrder",
    "EvidencePhoto",
    "FieldError",
    "IncidentNotOnWorkOrder",
    "PlannedClosure",
    "PlannedClosureIn",
    "PlannedClosureRejected",
    "RepairCostIn",
    "RepairRecord",
    "RepairRecordIn",
    "RepairRecordRejected",
    "ValidatedRepairRecord",
    "WorkOrderCloseRejected",
    "WorkOrderClosingService",
    "WorkOrderNotFound",
    "WorkOrderNotOpen",
    "close_problems",
    "close_request_errors",
    "cost_problems",
    "evidence_problems",
    "load_repair_records",
    "validate_planned_closure",
    "validate_repair_record",
]
