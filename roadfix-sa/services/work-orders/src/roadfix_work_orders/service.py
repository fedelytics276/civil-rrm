"""Work_Order creation and assignment (Requirements 10.1, 10.2, 10.8, 18.5, 24.11).

:class:`WorkOrderService` holds the logic; :mod:`roadfix_work_orders.api` (FastAPI) only calls
it. "Now" comes from the Audit_Log clock (an injectable :class:`~roadfix_common.clock.Clock`);
the assignment date is its SAST calendar date.

**Request (10.1).** A Roads_Manager (``work_order:create`` and ``work_order:assign``, own
Authority) names either 1 to 100 distinct Incidents or one work package, and the assignee:
an in-house team or a Contractor (both are ``contractor`` rows; an in-house team has
``is_in_house`` and an owning Authority). :func:`validate_work_order_request` refuses a request
that names both or neither selection, too few or too many Incidents, an Incident twice, or no
assignee, with :class:`WorkOrderInvalid` naming each failing field. Nothing is read or written.

**Checks.** In one transaction the work package (if any) is locked, then the selected Incidents
in id order (``FOR UPDATE``), so two concurrent Work_Orders cannot both take an Incident. Any
failing check refuses the Work_Order with :class:`WorkOrderRejected`, which carries every
failing field (``errors``) and every failing Incident with all its reasons (``failures``), and
nothing is created or changed (10.2, 10.8, 24.11):

* work package: unknown, of another Authority (recorded as a rejected access), closed, or with
  more than 100 Incidents (work packages hold up to 200, 9.6);
* assignee: unknown; an in-house team of another Authority; a Contractor with no accreditation
  record, whose latest accreditation expired before the assignment date, or whose accreditation
  only starts after it ("not currently accredited", 10.2). The accreditation covering the
  assignment date is stored on the Work_Order;
* each Incident (:class:`WorkOrderFailureReason`): ``not found``; ``not assigned to your
  Authority`` (nothing else is returned, and the attempt is recorded in the Audit_Log as a
  rejected access, 17.7); ``not verified or assigned``; ``already on another open Work_Order``;
  ``auto-verified, awaiting confirmation`` (a Triage_Officer must confirm it before dispatch,
  24.11). An Incident has this last mark while ``incident.auto_verified_awaiting_confirmation``
  is true; the Fusion_Engine (task 19) sets and clears it. ``rework for the original
  Contractor``: the Incident has an open ``rework_assignment`` (a failed inspection, 11.4, or a
  warranty claim, 11.7, recorded by the QA_Service) and the assignee is not the Contractor or
  in-house team named on it.

**Creation (10.1, 18.5).** The Work_Order is written with status ``open``, its assignee, the
covering accreditation, the work package, and the Authority configuration in force at creation
(:func:`~roadfix_common.config.config_in_force`) as ``config_snapshot``. Each Incident gets a
``work_order_line`` in selection order and status ``scheduled``. A work package used for the
Work_Order is closed and linked (``work_order.work_package_id``), so a package yields at most
one Work_Order. The Audit_Log gets one ``create`` entry for the Work_Order, one ``change``
entry per Incident (previous and new status) and one for the closed package, all in the same
transaction. After commit one :class:`~roadfix_common.events.IncidentStatusChanged` (cause
``work order created``) is published per Incident.

**For later tasks.** :func:`load_work_order` reads a Work_Order and its Incidents on a
caller's connection (optionally locked) for closing (10.2), QA (10.3) and Finance (10.4).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field
from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.auth.principal import DenialReason
from roadfix_common.config import ConfigSnapshot, config_in_force
from roadfix_common.domain import (
    WORK_ORDER_ELIGIBLE_STATUSES,
    DomainModel,
    IncidentStatus,
    Severity,
    WorkOrderStatus,
    WorkPackageStatus,
)
from roadfix_common.events import (
    IncidentStatusChanged,
    InMemoryStatusChangeBus,
    StatusChangeCause,
    StatusChangePublisher,
)
from roadfix_risk.planning import WORK_PACKAGE_RECORD_TYPE, WorkPackage, close_work_package, load_work_package
from sqlalchemy import Connection, Row, text
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

WORK_ORDER_RECORD_TYPE = "work_order"
INCIDENT_RECORD_TYPE = "incident"
MIN_WORK_ORDER_INCIDENTS = 1
MAX_WORK_ORDER_INCIDENTS = 100

CREATE_PERMISSION = Permission.WORK_ORDER_CREATE
ASSIGN_PERMISSION = Permission.WORK_ORDER_ASSIGN
AWAITING_CONFIRMATION_MESSAGE = "A Triage_Officer must confirm the Incident before dispatch"


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_OPEN_ORDER = _literal(WorkOrderStatus.OPEN.value)

# --- SQL ----------------------------------------------------------------------------------------

_LOCK_SELECTED = text(
    "SELECT i.id, i.authority_id, i.status, i.severity, i.auto_verified_awaiting_confirmation AS awaiting,"
    " (SELECT r.contractor_id FROM rework_assignment r"
    "  WHERE r.incident_id = i.id AND r.completed_work_order_id IS NULL) AS rework_contractor_id"
    " FROM incident i WHERE i.id = ANY(CAST(:ids AS uuid[])) ORDER BY i.id FOR UPDATE OF i"
)

# A separate statement after the locks are held, so it sees Work_Orders committed meanwhile.
_OPEN_LINES = text(
    f"""
    SELECT l.incident_id, l.work_order_id
    FROM work_order_line l JOIN work_order o ON o.id = l.work_order_id
    WHERE o.status = {_OPEN_ORDER} AND l.incident_id = ANY(CAST(:ids AS uuid[]))
    ORDER BY o.created_at, o.id
    """
)

_ASSIGNEE = text(
    """
    SELECT c.id, c.name, c.is_in_house, c.authority_id,
           (SELECT a.id FROM contractor_accreditation a
            WHERE a.contractor_id = c.id AND a.accredited_on <= :today AND a.expires_on >= :today
            ORDER BY a.expires_on DESC, a.id LIMIT 1) AS accreditation_id,
           (SELECT max(a.expires_on) FROM contractor_accreditation a WHERE a.contractor_id = c.id) AS latest_expiry,
           (SELECT min(a.accredited_on) FROM contractor_accreditation a
            WHERE a.contractor_id = c.id AND a.expires_on >= :today) AS next_start
    FROM contractor c WHERE c.id = :id
    FOR SHARE OF c
    """
)

_INSERT_ORDER = text(
    """
    INSERT INTO work_order (id, authority_id, status, contractor_id, accreditation_id, work_package_id,
                            config_snapshot, config_version, created_by, created_at)
    VALUES (:id, :authority_id, :status, :contractor_id, :accreditation_id, :work_package_id,
            CAST(:config_snapshot AS jsonb), :config_version, :created_by, :created_at)
    """
)

_INSERT_LINE = text(
    "INSERT INTO work_order_line (work_order_id, incident_id, position) VALUES (:order_id, :incident_id, :position)"
)

_SCHEDULE = text(
    f"UPDATE incident SET status = {_literal(IncidentStatus.SCHEDULED.value)}, updated_at = :now"
    " WHERE id = ANY(CAST(:ids AS uuid[]))"
)

_READ_ORDER = (
    "SELECT o.id, o.authority_id, o.status, o.contractor_id, c.is_in_house, o.accreditation_id, o.work_package_id,"
    " o.config_snapshot, o.created_by, o.created_at, o.closed_at, o.closed_by"
    " FROM work_order o JOIN contractor c ON c.id = o.contractor_id WHERE o.id = :id"
)
_SELECT_ORDER = text(_READ_ORDER)
_LOCK_ORDER = text(_READ_ORDER + " FOR UPDATE OF o")
_ORDER_LINES = text("SELECT incident_id FROM work_order_line WHERE work_order_id = :id ORDER BY position")


# --- Models -------------------------------------------------------------------------------------


class WorkOrderRequest(DomainModel):
    """A Roads_Manager's Work_Order (10.1): Incidents or a work package, and the assignee.

    The bounds are checked by :func:`validate_work_order_request` so the error names each
    failing field. ``authority_id`` defaults to the Authority of the caller's role binding.
    """

    incident_ids: list[UUID] | None = None
    work_package_id: UUID | None = None
    contractor_id: UUID | None = None
    """The in-house team or Contractor to assign the Work_Order to."""
    authority_id: str | None = Field(default=None, max_length=100)


class WorkOrder(DomainModel):
    work_order_id: UUID
    authority_id: str
    status: WorkOrderStatus
    contractor_id: UUID
    """The assigned in-house team or Contractor."""
    in_house: bool
    """The assignee is an in-house team of the Authority."""
    accreditation_id: UUID | None
    """The Contractor accreditation covering the assignment date; ``None`` for an in-house team."""
    work_package_id: UUID | None
    """The work package the Work_Order was created for, if any."""
    config: ConfigSnapshot
    """The Authority configuration in force at creation (18.5)."""
    created_by: str
    created_at: datetime
    closed_at: datetime | None
    closed_by: str | None
    incident_ids: tuple[UUID, ...]
    """Incidents on the Work_Order in selection order."""


class WorkOrderErrorCode(StrEnum):
    SELECTION = "selection"
    """Neither or both of Incidents and a work package were named."""
    INCIDENT_COUNT = "incident_count"
    DUPLICATE_INCIDENTS = "duplicate_incidents"
    MISSING_ASSIGNEE = "missing_assignee"
    UNKNOWN_ASSIGNEE = "unknown_assignee"
    IN_HOUSE_TEAM_OF_OTHER_AUTHORITY = "in_house_team_of_other_authority"
    NOT_ACCREDITED = "not_accredited"
    """The Contractor is not currently accredited (10.2)."""
    UNKNOWN_WORK_PACKAGE = "unknown_work_package"
    WORK_PACKAGE_OTHER_AUTHORITY = "work_package_other_authority"
    WORK_PACKAGE_CLOSED = "work_package_closed"


class WorkOrderFieldError(DomainModel):
    field: str
    code: WorkOrderErrorCode
    message: str


class WorkOrderFailureReason(StrEnum):
    """Why an Incident cannot be put on the Work_Order (10.8, 24.11)."""

    NOT_FOUND = "not found"
    OTHER_AUTHORITY = "not assigned to your Authority"
    NOT_ELIGIBLE_STATUS = "not verified or assigned"
    ON_OPEN_WORK_ORDER = "already on another open Work_Order"
    AWAITING_CONFIRMATION = "auto-verified, awaiting confirmation"
    REWORK_FOR_ORIGINAL_CONTRACTOR = "rework for the original Contractor"
    """The Incident is a failed or warranty repair to be reworked at R0 by another assignee (11.4, 11.7)."""


class WorkOrderFailure(DomainModel):
    """One ineligible Incident of a refused Work_Order, with every reason it fails."""

    incident_id: UUID
    reasons: tuple[WorkOrderFailureReason, ...]
    message: str
    status: IncidentStatus | None = None
    """The Incident's status when it is ``not verified or assigned``."""
    work_order_id: UUID | None = None
    """The open Work_Order the Incident is already on."""


# --- Errors -------------------------------------------------------------------------------------


class WorkOrderError(Exception):
    """Base of the Work_Order refusals."""


class WorkOrderInputInvalid(WorkOrderError, ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


class WorkOrderInvalid(WorkOrderError, ValueError):
    """The request is malformed; nothing was read or changed."""

    def __init__(self, errors: Sequence[WorkOrderFieldError]) -> None:
        if not errors:
            raise ValueError("an invalid Work_Order request needs at least one error")
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in self.errors))


class WorkOrderRejected(WorkOrderError, ValueError):
    """The assignee, work package or an Incident fails; no Work_Order was created (10.2, 10.8, 24.11)."""

    def __init__(
        self, errors: Sequence[WorkOrderFieldError] = (), failures: Sequence[WorkOrderFailure] = ()
    ) -> None:
        if not errors and not failures:
            raise ValueError("a rejected Work_Order needs at least one error or failing Incident")
        self.errors = tuple(errors)
        self.failures = tuple(failures)
        parts = [f"{e.field}: {e.message}" for e in self.errors]
        parts += [f"Incident {f.incident_id}: {f.message}" for f in self.failures]
        super().__init__("; ".join(parts))


# --- Pure validation ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParsedRequest:
    incident_ids: tuple[UUID, ...] | None
    """The selected Incidents in order, or ``None`` for a work package."""
    work_package_id: UUID | None
    contractor_id: UUID


@dataclass(frozen=True, slots=True)
class SelectedIncident:
    """What the eligibility checks need to know about one selected Incident."""

    incident_id: UUID
    authority_id: str | None
    status: IncidentStatus
    awaiting_confirmation: bool = False
    """Marked "auto-verified, awaiting confirmation" (24.11)."""
    open_work_order_id: UUID | None = None
    severity: Severity | None = None
    rework_contractor_id: UUID | None = None
    """The original Contractor or in-house team of an open rework at R0 (11.4, 11.7)."""


@dataclass(frozen=True, slots=True)
class Assignee:
    """The in-house team or Contractor named on a Work_Order, with its accreditation on the assignment date."""

    contractor_id: UUID
    name: str
    is_in_house: bool
    authority_id: str | None
    accreditation_id: UUID | None = None
    """The accreditation covering the assignment date, if any."""
    latest_expiry: date | None = None
    """The latest expiry date of any accreditation record; ``None`` with no record."""
    next_start: date | None = None
    """The earliest start of an accreditation not yet expired on the assignment date."""


def _count_error(count: int, *, field: str, what: str) -> WorkOrderFieldError:
    return WorkOrderFieldError(
        field=field,
        code=WorkOrderErrorCode.INCIDENT_COUNT,
        message=(
            f"A Work_Order holds {MIN_WORK_ORDER_INCIDENTS} to {MAX_WORK_ORDER_INCIDENTS} Incidents;"
            f" {count} {what}"
        ),
    )


def validate_work_order_request(request: WorkOrderRequest) -> ParsedRequest:
    """The parsed request, or :class:`WorkOrderInvalid` naming each failing field."""
    errors: list[WorkOrderFieldError] = []
    ids = request.incident_ids
    package = request.work_package_id
    if (ids is None) == (package is None):
        errors.append(
            WorkOrderFieldError(
                field="incident_ids" if ids is None else "work_package_id",
                code=WorkOrderErrorCode.SELECTION,
                message="Select either 1 to 100 Incidents or one work package",
            )
        )
    elif ids is not None:
        if not MIN_WORK_ORDER_INCIDENTS <= len(ids) <= MAX_WORK_ORDER_INCIDENTS:
            errors.append(_count_error(len(ids), field="incident_ids", what="selected"))
        counts: dict[UUID, int] = defaultdict(int)
        for incident_id in ids:
            counts[incident_id] += 1
        repeated = [i for i, n in counts.items() if n > 1]
        if repeated:
            errors.append(
                WorkOrderFieldError(
                    field="incident_ids",
                    code=WorkOrderErrorCode.DUPLICATE_INCIDENTS,
                    message=f"Incidents selected more than once: {', '.join(str(i) for i in repeated)}",
                )
            )
    if request.contractor_id is None:
        errors.append(
            WorkOrderFieldError(
                field="contractor_id",
                code=WorkOrderErrorCode.MISSING_ASSIGNEE,
                message="Select the in-house team or accredited Contractor to assign the Work_Order to",
            )
        )
    if errors:
        raise WorkOrderInvalid(errors)
    assert request.contractor_id is not None
    return ParsedRequest(
        incident_ids=None if ids is None else tuple(ids),
        work_package_id=package,
        contractor_id=request.contractor_id,
    )


def assignee_errors(
    assignee: Assignee | None, contractor_id: UUID, authority_id: str, assignment_date: date
) -> list[WorkOrderFieldError]:
    """Why the assignee cannot take a Work_Order of ``authority_id`` on ``assignment_date`` (10.2)."""
    field = "contractor_id"
    if assignee is None:
        return [
            WorkOrderFieldError(
                field=field,
                code=WorkOrderErrorCode.UNKNOWN_ASSIGNEE,
                message=f"No in-house team or Contractor has identifier {contractor_id}",
            )
        ]
    if assignee.is_in_house:
        if assignee.authority_id == authority_id:
            return []
        return [
            WorkOrderFieldError(
                field=field,
                code=WorkOrderErrorCode.IN_HOUSE_TEAM_OF_OTHER_AUTHORITY,
                message=f"In-house team {assignee.name} belongs to another Authority",
            )
        ]
    if assignee.accreditation_id is not None:
        return []
    if assignee.latest_expiry is None:
        detail = "it has no accreditation record"
    elif assignee.latest_expiry < assignment_date:
        detail = f"its accreditation expired on {assignee.latest_expiry.isoformat()}"
    else:
        start = assignee.next_start.isoformat() if assignee.next_start is not None else "a later date"
        detail = f"its accreditation starts on {start}"
    return [
        WorkOrderFieldError(
            field=field,
            code=WorkOrderErrorCode.NOT_ACCREDITED,
            message=f"Contractor {assignee.name} is not currently accredited: {detail}",
        )
    ]


def work_package_errors(package: WorkPackage | None, work_package_id: UUID, authority_id: str) -> list[WorkOrderFieldError]:
    """Why the work package cannot become a Work_Order of ``authority_id``."""
    field = "work_package_id"
    if package is None:
        return [
            WorkOrderFieldError(
                field=field,
                code=WorkOrderErrorCode.UNKNOWN_WORK_PACKAGE,
                message=f"No work package has identifier {work_package_id}",
            )
        ]
    if package.authority_id != authority_id:
        return [
            WorkOrderFieldError(
                field=field,
                code=WorkOrderErrorCode.WORK_PACKAGE_OTHER_AUTHORITY,
                message="The work package is not one of your Authority's",
            )
        ]
    errors: list[WorkOrderFieldError] = []
    if package.status is not WorkPackageStatus.OPEN:
        errors.append(
            WorkOrderFieldError(
                field=field, code=WorkOrderErrorCode.WORK_PACKAGE_CLOSED, message="The work package is closed"
            )
        )
    count = len(package.incident_ids)
    if not MIN_WORK_ORDER_INCIDENTS <= count <= MAX_WORK_ORDER_INCIDENTS:
        errors.append(_count_error(count, field=field, what="in the work package"))
    return errors


def work_order_failures(
    selection: Sequence[UUID],
    authority_id: str,
    found: Mapping[UUID, SelectedIncident],
    contractor_id: UUID | None = None,
) -> tuple[WorkOrderFailure, ...]:
    """Every ineligible Incident of ``selection`` with all its reasons, in selection order (10.8, 24.11).

    ``found`` holds the selected Incidents that exist. Nothing but the reason is returned for
    an Incident not assigned to ``authority_id``. With ``contractor_id`` (the assignee), an
    Incident with an open rework for another Contractor or in-house team fails (11.4, 11.7).
    """
    failures: list[WorkOrderFailure] = []
    for incident_id in selection:
        row = found.get(incident_id)
        if row is None:
            failures.append(
                WorkOrderFailure(
                    incident_id=incident_id,
                    reasons=(WorkOrderFailureReason.NOT_FOUND,),
                    message="No Incident has this identifier",
                )
            )
            continue
        if row.authority_id != authority_id:
            failures.append(
                WorkOrderFailure(
                    incident_id=incident_id,
                    reasons=(WorkOrderFailureReason.OTHER_AUTHORITY,),
                    message="The Incident is not assigned to your Authority",
                )
            )
            continue
        reasons: list[WorkOrderFailureReason] = []
        messages: list[str] = []
        if row.status not in WORK_ORDER_ELIGIBLE_STATUSES:
            reasons.append(WorkOrderFailureReason.NOT_ELIGIBLE_STATUS)
            messages.append(f'The Incident is "{row.status.value}"; only verified or assigned Incidents can be scheduled')
        if row.open_work_order_id is not None:
            reasons.append(WorkOrderFailureReason.ON_OPEN_WORK_ORDER)
            messages.append(f"The Incident is already on open Work_Order {row.open_work_order_id}")
        if row.awaiting_confirmation:
            reasons.append(WorkOrderFailureReason.AWAITING_CONFIRMATION)
            messages.append(f'The Incident is "auto-verified, awaiting confirmation". {AWAITING_CONFIRMATION_MESSAGE}')
        if (
            contractor_id is not None
            and row.rework_contractor_id is not None
            and row.rework_contractor_id != contractor_id
        ):
            reasons.append(WorkOrderFailureReason.REWORK_FOR_ORIGINAL_CONTRACTOR)
            messages.append(
                "The Incident must be reworked at R0 by the original Contractor or in-house team"
                f" {row.rework_contractor_id}"
            )
        if reasons:
            failures.append(
                WorkOrderFailure(
                    incident_id=incident_id,
                    reasons=tuple(reasons),
                    message="; ".join(messages),
                    status=row.status if WorkOrderFailureReason.NOT_ELIGIBLE_STATUS in reasons else None,
                    work_order_id=row.open_work_order_id,
                )
            )
    return tuple(failures)


# --- Lookup for closing, QA and Finance ---------------------------------------------------------


def _work_order(row: Row[Any], incident_ids: Sequence[UUID]) -> WorkOrder:
    return WorkOrder(
        work_order_id=row.id,
        authority_id=row.authority_id,
        status=WorkOrderStatus(row.status),
        contractor_id=row.contractor_id,
        in_house=row.is_in_house,
        accreditation_id=row.accreditation_id,
        work_package_id=row.work_package_id,
        config=ConfigSnapshot.model_validate(row.config_snapshot),
        created_by=row.created_by,
        created_at=row.created_at,
        closed_at=row.closed_at,
        closed_by=row.closed_by,
        incident_ids=tuple(incident_ids),
    )


def load_work_order(connection: Connection, work_order_id: UUID, *, for_update: bool = False) -> WorkOrder | None:
    """The Work_Order and its Incidents in selection order, or ``None``.

    ``for_update`` locks the Work_Order row until the caller's transaction ends. No access
    check is made.
    """
    row = connection.execute(_LOCK_ORDER if for_update else _SELECT_ORDER, {"id": work_order_id}).one_or_none()
    if row is None:
        return None
    lines = connection.execute(_ORDER_LINES, {"id": work_order_id}).scalars().all()
    return _work_order(row, lines)


# --- Service ------------------------------------------------------------------------------------


def _severity(value: str | None) -> Severity | None:
    return None if value is None else Severity(value)


class WorkOrderService:
    """Creates Work_Orders and assigns them to in-house teams or accredited Contractors."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        publisher: StatusChangePublisher | None = None,
    ) -> None:
        self._factory = factory
        self._access = access
        self.publisher: StatusChangePublisher = publisher if publisher is not None else InMemoryStatusChangeBus()

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    def _authority(self, principal: Principal, authority_id: str | None) -> str:
        """The Authority the Work_Order is for: the given one (authorised), else the caller's only one."""
        if authority_id is None:
            visible = principal.authority_filter(CREATE_PERMISSION)
            if visible is None or len(visible) != 1:
                raise WorkOrderInputInvalid("authority_id", "Name the Authority")
            authority_id = next(iter(visible))
        resource = ResourceRef(WORK_ORDER_RECORD_TYPE, "new", ResourceScope(authority_id=authority_id))
        self._access.authorize(principal, CREATE_PERMISSION, resource)
        self._access.authorize(principal, ASSIGN_PERMISSION, resource)
        return authority_id

    def create_work_order(self, principal: Principal, request: WorkOrderRequest) -> WorkOrder:
        """Create an open Work_Order and schedule its Incidents (10.1), or refuse it unchanged.

        Raises ``AccessDenied``, :class:`WorkOrderInputInvalid` (no single Authority),
        :class:`WorkOrderInvalid`, :class:`WorkOrderRejected` (10.2, 10.8, 24.11) or
        ``AuditWriteError``.
        """
        new = ResourceRef(WORK_ORDER_RECORD_TYPE, "new")
        self._access.require(principal, CREATE_PERMISSION, new)
        self._access.require(principal, ASSIGN_PERMISSION, new)
        authority = self._authority(principal, request.authority_id)
        parsed = validate_work_order_request(request)
        order_id = uuid4()
        denied: list[ResourceRef] = []
        events: list[IncidentStatusChanged] = []
        try:
            with audited_transaction(self._factory, self.audit) as tx:
                connection = tx.session.connection()
                now = self.audit.clock.now()
                errors: list[WorkOrderFieldError] = []

                package: WorkPackage | None = None
                selection: tuple[UUID, ...] = parsed.incident_ids or ()
                if parsed.work_package_id is not None:
                    package = load_work_package(connection, parsed.work_package_id, for_update=True)
                    package_errors = work_package_errors(package, parsed.work_package_id, authority)
                    errors += package_errors
                    if any(e.code is WorkOrderErrorCode.WORK_PACKAGE_OTHER_AUTHORITY for e in package_errors):
                        denied.append(ResourceRef(WORK_PACKAGE_RECORD_TYPE, str(parsed.work_package_id)))
                    elif package is not None and len(package.incident_ids) <= MAX_WORK_ORDER_INCIDENTS:
                        selection = package.incident_ids

                assignee = self._assignee(connection, parsed.contractor_id, now.date())
                errors += assignee_errors(assignee, parsed.contractor_id, authority, now.date())

                found = self._lock_incidents(connection, selection)
                failures = work_order_failures(selection, authority, found, parsed.contractor_id)
                denied += [
                    ResourceRef(INCIDENT_RECORD_TYPE, str(f.incident_id))
                    for f in failures
                    if WorkOrderFailureReason.OTHER_AUTHORITY in f.reasons
                ]
                if errors or failures:
                    raise WorkOrderRejected(errors, failures)
                assert assignee is not None

                snapshot = config_in_force(connection, authority, now)
                connection.execute(
                    _INSERT_ORDER,
                    {
                        "id": order_id,
                        "authority_id": authority,
                        "status": WorkOrderStatus.OPEN.value,
                        "contractor_id": assignee.contractor_id,
                        "accreditation_id": assignee.accreditation_id,
                        "work_package_id": parsed.work_package_id,
                        "config_snapshot": snapshot.model_dump_json(),
                        "config_version": snapshot.version,
                        "created_by": principal.subject,
                        "created_at": now,
                    },
                )
                connection.execute(
                    _INSERT_LINE,
                    [
                        {"order_id": order_id, "incident_id": incident_id, "position": n}
                        for n, incident_id in enumerate(selection, start=1)
                    ],
                )
                connection.execute(_SCHEDULE, {"ids": list(selection), "now": now})
                if package is not None:
                    close_work_package(connection, package.work_package_id, now)

                tx.record(
                    AuditRecord(
                        actor=principal.subject,
                        action_type=AuditActionType.CREATE,
                        record_type=WORK_ORDER_RECORD_TYPE,
                        record_id=str(order_id),
                        new_value={
                            "authority_id": authority,
                            "status": WorkOrderStatus.OPEN,
                            "contractor_id": assignee.contractor_id,
                            "in_house": assignee.is_in_house,
                            "accreditation_id": assignee.accreditation_id,
                            "work_package_id": parsed.work_package_id,
                            "config_version": snapshot.version,
                            "incident_ids": list(selection),
                        },
                    )
                )
                for incident_id in selection:
                    row = found[incident_id]
                    entry = tx.record(
                        AuditRecord(
                            actor=principal.subject,
                            action_type=AuditActionType.CHANGE,
                            record_type=INCIDENT_RECORD_TYPE,
                            record_id=str(incident_id),
                            previous_value={"status": row.status},
                            new_value={
                                "status": IncidentStatus.SCHEDULED,
                                "work_order_id": order_id,
                                "cause": StatusChangeCause.WORK_ORDER_CREATED,
                            },
                        )
                    )
                    events.append(
                        IncidentStatusChanged(
                            incident_id=incident_id,
                            previous_status=row.status,
                            new_status=IncidentStatus.SCHEDULED,
                            changed_at=entry.occurred_at,
                            actor=principal.subject,
                            cause=StatusChangeCause.WORK_ORDER_CREATED,
                            audit_entry_id=entry.id,
                            authority_id=authority,
                            severity=row.severity,
                            work_order_id=order_id,
                        )
                    )
                if package is not None:
                    tx.record(
                        AuditRecord(
                            actor=principal.subject,
                            action_type=AuditActionType.CHANGE,
                            record_type=WORK_PACKAGE_RECORD_TYPE,
                            record_id=str(package.work_package_id),
                            previous_value={"status": package.status},
                            new_value={"status": WorkPackageStatus.CLOSED, "closed_at": now, "work_order_id": order_id},
                        )
                    )
                order = load_work_order(connection, order_id)
                assert order is not None
        except WorkOrderRejected:
            for resource in denied:
                permission = CREATE_PERMISSION
                self._access.record_denial(principal, permission, resource, DenialReason.OUTSIDE_AUTHORITY_SCOPE)
            raise
        for event in events:
            self._publish(event)
        return order

    @staticmethod
    def _assignee(connection: Connection, contractor_id: UUID, today: date) -> Assignee | None:
        row = connection.execute(_ASSIGNEE, {"id": contractor_id, "today": today}).one_or_none()
        if row is None:
            return None
        return Assignee(
            contractor_id=row.id,
            name=row.name,
            is_in_house=row.is_in_house,
            authority_id=row.authority_id,
            accreditation_id=row.accreditation_id,
            latest_expiry=row.latest_expiry,
            next_start=row.next_start,
        )

    @staticmethod
    def _lock_incidents(connection: Connection, selection: Sequence[UUID]) -> dict[UUID, SelectedIncident]:
        if not selection:
            return {}
        ids = list(selection)
        locked = connection.execute(_LOCK_SELECTED, {"ids": ids}).all()
        open_lines: dict[UUID, UUID] = {}
        for line in connection.execute(_OPEN_LINES, {"ids": ids}):
            open_lines.setdefault(line.incident_id, line.work_order_id)
        return {
            r.id: SelectedIncident(
                incident_id=r.id,
                authority_id=r.authority_id,
                status=IncidentStatus(r.status),
                awaiting_confirmation=bool(r.awaiting),
                open_work_order_id=open_lines.get(r.id),
                severity=_severity(r.severity),
                rework_contractor_id=r.rework_contractor_id,
            )
            for r in locked
        }

    def _publish(self, event: IncidentStatusChanged) -> None:
        try:
            self.publisher.publish(event)
        except Exception:
            logger.exception("could not publish status change %s of Incident %s", event.event_id, event.incident_id)


__all__ = [
    "AWAITING_CONFIRMATION_MESSAGE",
    "MAX_WORK_ORDER_INCIDENTS",
    "MIN_WORK_ORDER_INCIDENTS",
    "WORK_ORDER_RECORD_TYPE",
    "Assignee",
    "ParsedRequest",
    "SelectedIncident",
    "WorkOrder",
    "WorkOrderError",
    "WorkOrderErrorCode",
    "WorkOrderFailure",
    "WorkOrderFailureReason",
    "WorkOrderFieldError",
    "WorkOrderInputInvalid",
    "WorkOrderInvalid",
    "WorkOrderRejected",
    "WorkOrderRequest",
    "WorkOrderService",
    "assignee_errors",
    "load_work_order",
    "validate_work_order_request",
    "work_order_failures",
    "work_package_errors",
]
