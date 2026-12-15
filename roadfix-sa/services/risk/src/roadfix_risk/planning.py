"""Risk-based planning: the Roads_Manager's ranked list and work packages
(Requirements 9.5, 9.6, 9.8).

:class:`PlanningService` holds the logic; :mod:`roadfix_risk.api` (FastAPI) only calls it.
"Now" comes from the Audit_Log clock (an injectable :class:`~roadfix_common.clock.Clock`).

**Open Incidents.** Requirement 9.5 defines an open Incident for planning as one with status
verified, assigned or scheduled (:data:`PLANNING_OPEN_STATUSES`, the statuses the Risk_Engine
scores). A ``received`` Incident is not yet verified and has no Risk_Score.

**Ranked list (9.5, 9.7).** :meth:`PlanningService.ranked_incidents` lists an Authority's open
Incidents by descending Risk_Score; equal scores are ordered by the earliest date reported
(:data:`REPORTED_AT_SQL`: the earlier of ``incident.created_at`` and the first linked Report's
``received_at``, so a Report merged in from an older Incident counts), then by Incident id so
pages are stable. An Incident verified so recently that the Risk_Engine has not yet scored it
(within the 15 minutes of 9.1) is listed after every scored Incident. Each row carries
``risk_partial`` and the missing factors (9.7), and the open work package the Incident is in.
It needs ``incident:read``; a Roads_Manager sees the Authority of the role binding.

**Work packages (9.6, 9.8).** :meth:`PlanningService.create_work_package` creates a package of
2 to 200 distinct Incidents for the Roads_Manager's Authority with a Roads_Manager-specified
distance of 50 m to 5,000 m (whole metres). Every pair of selected Incidents must lie within
that distance of each other, measured on the WGS84 spheroid between Incident locations
(``ST_DWithin`` on ``geography``, inclusive). A selection that is too small or too large,
repeats an Incident or has a distance out of range is refused with :class:`WorkPackageInvalid`
naming each failing field. Otherwise each selected Incident is checked, and if any fails the
package is refused with :class:`WorkPackageRejected` listing every failing Incident and all of
its reasons (:class:`WorkPackageFailureReason`):

* ``not found``: no Incident has the id;
* ``belongs to another Authority``: the Incident is not assigned to the Roads_Manager's
  Authority. Nothing else about it is returned, and the attempt is recorded in the Audit_Log
  as a rejected access (Requirement 17.7);
* ``not open``: status other than verified, assigned or scheduled;
* ``already in another open work package``;
* ``outside the specified distance``: the Incident lies farther than the distance from at
  least one other selected Incident of the Authority (each such Incident is named).

A refused package changes nothing (9.8). Package creation needs ``work_order:create`` (work
packages are planning for Work_Orders) and writes the package, its members and one Audit_Log
entry in one transaction. The selected Incidents are locked ``FOR UPDATE`` in id order before
the checks, so two concurrent packages cannot both take the same Incident. Creating a package
does not change any Incident.

**Lookup for Work_Orders.** :func:`load_work_package` reads a package and its members on a
caller's connection (optionally locked), for the Work_Order_Service (10.1), which applies its
own eligibility rules (10.8) to the members. Creating the package's Work_Order closes the
package (:func:`close_work_package`), so a package yields at most one Work_Order.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import Field
from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.auth.principal import DenialReason
from roadfix_common.config import RiskFactor
from roadfix_common.domain import (
    RISK_SCORED_STATUSES,
    DomainModel,
    IncidentStatus,
    Severity,
    WorkPackageStatus,
)
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

INCIDENT_RECORD_TYPE = "incident"
WORK_PACKAGE_RECORD_TYPE = "work_package"
RANKED_LIST_RECORD_TYPE = "ranked_incident_list"

PLANNING_OPEN_STATUSES: frozenset[IncidentStatus] = RISK_SCORED_STATUSES
"""Open Incidents for the ranked list and work packages: verified, assigned, scheduled (9.5)."""

MIN_WORK_PACKAGE_INCIDENTS = 2
MAX_WORK_PACKAGE_INCIDENTS = 200
MIN_WORK_PACKAGE_DISTANCE_M = 50
MAX_WORK_PACKAGE_DISTANCE_M = 5_000

CREATE_PERMISSION = Permission.WORK_ORDER_CREATE
READ_PERMISSION = Permission.WORK_ORDER_READ
RANKED_LIST_PERMISSION = Permission.INCIDENT_READ


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_OPEN_STATUSES = ", ".join(_literal(s.value) for s in IncidentStatus if s in PLANNING_OPEN_STATUSES)
_OPEN_PACKAGE = _literal(WorkPackageStatus.OPEN.value)

REPORTED_AT_SQL = "LEAST(i.created_at, (SELECT min(r.received_at) FROM report r WHERE r.incident_id = i.id))"
"""When the Incident was first reported; ``LEAST`` ignores the NULL of an Incident with no Report."""

_OPEN_PACKAGE_OF = (
    "(SELECT m.work_package_id FROM work_package_incident m"
    f" JOIN work_package p ON p.id = m.work_package_id AND p.status = {_OPEN_PACKAGE}"
    " WHERE m.incident_id = i.id ORDER BY p.created_at, p.id LIMIT 1)"
)

_RANKED_WHERE = f"i.authority_id = :authority_id AND i.status IN ({_OPEN_STATUSES})"

_RANKED_COUNT = text(f"SELECT count(*) FROM incident i WHERE {_RANKED_WHERE}")

_RANKED = text(
    f"""
    SELECT i.id, i.status, i.severity, i.risk_score, i.risk_partial, i.risk_missing_factors,
           i.risk_calculated_at, i.risk_stale_since,
           ST_X(i.location) AS longitude, ST_Y(i.location) AS latitude,
           {REPORTED_AT_SQL} AS reported_at,
           {_OPEN_PACKAGE_OF} AS work_package_id
    FROM incident i
    WHERE {_RANKED_WHERE}
    ORDER BY i.risk_score DESC NULLS LAST, reported_at ASC, i.id ASC
    LIMIT :limit OFFSET :offset
    """
)

_LOCK_SELECTED = text(
    "SELECT i.id, i.authority_id, i.status FROM incident i"
    " WHERE i.id = ANY(CAST(:ids AS uuid[])) ORDER BY i.id FOR UPDATE OF i"
)

# A separate statement after the locks are held, so it sees packages committed meanwhile.
_OPEN_MEMBERSHIPS = text(
    f"""
    SELECT m.incident_id, m.work_package_id
    FROM work_package_incident m JOIN work_package p ON p.id = m.work_package_id
    WHERE p.status = {_OPEN_PACKAGE} AND m.incident_id = ANY(CAST(:ids AS uuid[]))
    ORDER BY p.created_at, p.id
    """
)

_FAR_PAIRS = text(
    """
    SELECT a.id AS a_id, b.id AS b_id, ST_Distance(a.location::geography, b.location::geography) AS distance_m
    FROM incident a JOIN incident b ON a.id < b.id
    WHERE a.id = ANY(CAST(:ids AS uuid[])) AND b.id = ANY(CAST(:ids AS uuid[]))
      AND NOT ST_DWithin(a.location::geography, b.location::geography, :distance)
    """
)

_INSERT_PACKAGE = text(
    "INSERT INTO work_package (id, authority_id, status, distance_m, created_by, created_at)"
    " VALUES (:id, :authority_id, :status, :distance_m, :created_by, :created_at)"
)

_INSERT_MEMBER = text(
    "INSERT INTO work_package_incident (work_package_id, incident_id, position) VALUES (:package_id, :incident_id, :position)"
)

_READ_PACKAGE = (
    "SELECT id, authority_id, status, distance_m, created_by, created_at, closed_at FROM work_package WHERE id = :id"
)
_SELECT_PACKAGE = text(_READ_PACKAGE)
_LOCK_PACKAGE = text(_READ_PACKAGE + " FOR UPDATE")
_PACKAGE_MEMBERS = text(
    "SELECT incident_id FROM work_package_incident WHERE work_package_id = :id ORDER BY position"
)
_CLOSE_PACKAGE = text(
    f"UPDATE work_package SET status = {_literal(WorkPackageStatus.CLOSED.value)}, closed_at = :at"
    f" WHERE id = :id AND status = {_OPEN_PACKAGE}"
)


# --- Models -------------------------------------------------------------------------------------


class RankedIncident(DomainModel):
    """One row of the Roads_Manager's ranked list."""

    rank: int
    """1 for the highest-risk open Incident of the Authority."""
    incident_id: UUID
    status: IncidentStatus
    severity: Severity | None
    risk_score: int | None
    """``None`` while the Risk_Engine has not yet scored a just-verified Incident."""
    risk_partial: bool
    """The Risk_Score is "partial": some factor inputs were unavailable (9.7)."""
    risk_missing_factors: tuple[RiskFactor, ...]
    """The factors whose input was unavailable and contributed 0 (9.7)."""
    risk_calculated_at: datetime | None
    risk_recalculation_pending: bool
    """An input or weight changed since the score was calculated; a new score is due (9.4)."""
    reported_at: datetime
    """Earliest date reported: the tie-break between equal Risk_Scores (9.5)."""
    longitude: float
    latitude: float
    work_package_id: UUID | None
    """The open work package the Incident is in, if any."""


class RankedIncidentList(DomainModel):
    authority_id: str
    total: int
    """Open Incidents of the Authority (all pages)."""
    items: tuple[RankedIncident, ...]


class WorkPackageRequest(DomainModel):
    """A Roads_Manager's selection for a work package (9.6).

    The bounds are checked by :func:`validate_work_package_request` so the error names each
    failing field. ``authority_id`` defaults to the Authority of the caller's role binding.
    """

    incident_ids: list[UUID] = Field(default_factory=list)
    distance_m: int | None = None
    authority_id: str | None = Field(default=None, max_length=100)


class WorkPackage(DomainModel):
    work_package_id: UUID
    authority_id: str
    status: WorkPackageStatus
    distance_m: int
    created_by: str
    created_at: datetime
    closed_at: datetime | None
    incident_ids: tuple[UUID, ...]
    """Member Incidents in selection order."""


class WorkPackageFieldError(DomainModel):
    field: str
    message: str


class WorkPackageFailureReason(StrEnum):
    """Why a selected Incident cannot be in the work package (9.8)."""

    NOT_FOUND = "not found"
    OTHER_AUTHORITY = "belongs to another Authority"
    NOT_OPEN = "not open"
    IN_OPEN_WORK_PACKAGE = "already in another open work package"
    OUTSIDE_DISTANCE = "outside the specified distance"


class WorkPackageFailure(DomainModel):
    """One failing Incident of a refused selection, with every reason it fails."""

    incident_id: UUID
    reasons: tuple[WorkPackageFailureReason, ...]
    message: str
    status: IncidentStatus | None = None
    """The Incident's status when it is ``not open``."""
    work_package_id: UUID | None = None
    """The open work package the Incident is already in."""
    beyond_incident_ids: tuple[UUID, ...] = ()
    """Selected Incidents farther than the distance from this one."""
    farthest_distance_m: float | None = None
    """Distance in metres to the farthest of :attr:`beyond_incident_ids`, to 0.1 m."""


# --- Errors -------------------------------------------------------------------------------------


class PlanningError(Exception):
    """Base of the planning refusals."""


class PlanningInputInvalid(PlanningError, ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


class WorkPackageInvalid(PlanningError, ValueError):
    """The selection or distance is out of bounds; nothing was changed (9.6)."""

    def __init__(self, errors: Sequence[WorkPackageFieldError]) -> None:
        if not errors:
            raise ValueError("an invalid work package request needs at least one error")
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in self.errors))


class WorkPackageRejected(PlanningError, ValueError):
    """At least one selected Incident fails; no work package was created and nothing changed (9.8)."""

    def __init__(self, failures: Sequence[WorkPackageFailure]) -> None:
        if not failures:
            raise ValueError("a rejected work package needs at least one failing Incident")
        self.failures = tuple(failures)
        super().__init__("; ".join(f"Incident {f.incident_id}: {f.message}" for f in self.failures))


class WorkPackageNotFound(PlanningError, LookupError):
    def __init__(self, work_package_id: UUID) -> None:
        super().__init__(f"Work package {work_package_id} does not exist")
        self.work_package_id = work_package_id


# --- Pure validation ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SelectedIncident:
    """What the work package checks need to know about one selected Incident."""

    incident_id: UUID
    authority_id: str | None
    status: IncidentStatus
    open_work_package_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class FarPair:
    """Two selected Incidents farther apart than the work package distance."""

    a: UUID
    b: UUID
    distance_m: float


def validate_work_package_request(incident_ids: Sequence[UUID], distance_m: int | None) -> tuple[UUID, ...]:
    """The selection in order, or :class:`WorkPackageInvalid` naming each failing field (9.6)."""
    errors: list[WorkPackageFieldError] = []
    count = len(incident_ids)
    if not MIN_WORK_PACKAGE_INCIDENTS <= count <= MAX_WORK_PACKAGE_INCIDENTS:
        errors.append(
            WorkPackageFieldError(
                field="incident_ids",
                message=(
                    f"Select between {MIN_WORK_PACKAGE_INCIDENTS} and {MAX_WORK_PACKAGE_INCIDENTS}"
                    f" Incidents; {count} selected"
                ),
            )
        )
    counts: dict[UUID, int] = defaultdict(int)
    for incident_id in incident_ids:
        counts[incident_id] += 1
    repeated = [i for i, n in counts.items() if n > 1]
    if repeated:
        listed = ", ".join(str(i) for i in repeated)
        errors.append(WorkPackageFieldError(field="incident_ids", message=f"Incidents selected more than once: {listed}"))
    if distance_m is None:
        errors.append(WorkPackageFieldError(field="distance_m", message="A distance in metres is required"))
    elif isinstance(distance_m, bool) or not (
        MIN_WORK_PACKAGE_DISTANCE_M <= distance_m <= MAX_WORK_PACKAGE_DISTANCE_M
    ):
        errors.append(
            WorkPackageFieldError(
                field="distance_m",
                message=(
                    f"The distance must be from {MIN_WORK_PACKAGE_DISTANCE_M:,} m to"
                    f" {MAX_WORK_PACKAGE_DISTANCE_M:,} m; got {distance_m}"
                ),
            )
        )
    if errors:
        raise WorkPackageInvalid(errors)
    return tuple(incident_ids)


def work_package_failures(
    selection: Sequence[UUID],
    authority_id: str,
    found: Mapping[UUID, SelectedIncident],
    far_pairs: Iterable[FarPair],
) -> tuple[WorkPackageFailure, ...]:
    """Every failing Incident of ``selection`` with all its reasons, in selection order (9.8).

    ``found`` holds the selected Incidents that exist; ``far_pairs`` the pairs of selected
    Incidents of ``authority_id`` farther apart than the distance. Pairs naming an Incident of
    another Authority are ignored, so nothing about such an Incident is disclosed.
    """
    own = {i for i, row in found.items() if row.authority_id == authority_id}
    beyond: dict[UUID, dict[UUID, float]] = defaultdict(dict)
    for pair in far_pairs:
        if pair.a in own and pair.b in own and pair.a != pair.b:
            beyond[pair.a][pair.b] = pair.distance_m
            beyond[pair.b][pair.a] = pair.distance_m
    failures: list[WorkPackageFailure] = []
    for incident_id in selection:
        row = found.get(incident_id)
        if row is None:
            failures.append(
                WorkPackageFailure(
                    incident_id=incident_id,
                    reasons=(WorkPackageFailureReason.NOT_FOUND,),
                    message="No Incident has this identifier",
                )
            )
            continue
        if incident_id not in own:
            failures.append(
                WorkPackageFailure(
                    incident_id=incident_id,
                    reasons=(WorkPackageFailureReason.OTHER_AUTHORITY,),
                    message="The Incident is not assigned to your Authority",
                )
            )
            continue
        reasons: list[WorkPackageFailureReason] = []
        messages: list[str] = []
        if row.status not in PLANNING_OPEN_STATUSES:
            reasons.append(WorkPackageFailureReason.NOT_OPEN)
            messages.append(f'The Incident is "{row.status.value}"; only verified, assigned or scheduled Incidents are open')
        if row.open_work_package_id is not None:
            reasons.append(WorkPackageFailureReason.IN_OPEN_WORK_PACKAGE)
            messages.append(f"The Incident is already in open work package {row.open_work_package_id}")
        far = beyond.get(incident_id, {})
        others = tuple(i for i in selection if i in far)
        farthest = round(max(far.values()), 1) if far else None
        if others:
            reasons.append(WorkPackageFailureReason.OUTSIDE_DISTANCE)
            listed = ", ".join(str(i) for i in others)
            messages.append(f"The Incident lies beyond the specified distance from Incidents {listed}")
        if reasons:
            failures.append(
                WorkPackageFailure(
                    incident_id=incident_id,
                    reasons=tuple(reasons),
                    message="; ".join(messages),
                    status=row.status if WorkPackageFailureReason.NOT_OPEN in reasons else None,
                    work_package_id=row.open_work_package_id,
                    beyond_incident_ids=others,
                    farthest_distance_m=farthest,
                )
            )
    return tuple(failures)


# --- Lookup for the Work_Order_Service ----------------------------------------------------------


def load_work_package(connection: Connection, work_package_id: UUID, *, for_update: bool = False) -> WorkPackage | None:
    """The work package and its members in selection order, or ``None``.

    ``for_update`` locks the package row until the caller's transaction ends (for the
    Work_Order_Service creating a Work_Order for the package, 10.1). No access check is made.
    """
    row = connection.execute(_LOCK_PACKAGE if for_update else _SELECT_PACKAGE, {"id": work_package_id}).one_or_none()
    if row is None:
        return None
    members = connection.execute(_PACKAGE_MEMBERS, {"id": work_package_id}).scalars().all()
    return WorkPackage(
        work_package_id=row.id,
        authority_id=row.authority_id,
        status=WorkPackageStatus(row.status),
        distance_m=row.distance_m,
        created_by=row.created_by,
        created_at=row.created_at,
        closed_at=row.closed_at,
        incident_ids=tuple(members),
    )


def close_work_package(connection: Connection, work_package_id: UUID, at: datetime) -> bool:
    """Close an open work package at ``at`` in the caller's transaction; ``False`` if it was not open.

    The Work_Order_Service closes a package when it creates the package's Work_Order (10.1),
    so its members are free for other packages. The caller records the Audit_Log entry.
    """
    return connection.execute(_CLOSE_PACKAGE, {"id": work_package_id, "at": at}).rowcount == 1


# --- Service ------------------------------------------------------------------------------------


def _missing_factors(values: Sequence[str] | None) -> tuple[RiskFactor, ...]:
    return tuple(RiskFactor(v) for v in values or ())


class PlanningService:
    """The ranked open-Incident list and work packages of an Authority."""

    def __init__(self, factory: sessionmaker[Session], access: AccessControl) -> None:
        self._factory = factory
        self._access = access

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    def _now(self) -> datetime:
        return self.audit.clock.now()

    def _authority(
        self, principal: Principal, permission: Permission, authority_id: str | None, resource: ResourceRef
    ) -> str:
        """The Authority a request is for: the given one (authorised), else the caller's only one."""
        if authority_id is not None:
            scoped = ResourceRef(resource.record_type, resource.record_id, ResourceScope(authority_id=authority_id))
            self._access.authorize(principal, permission, scoped)
            return authority_id
        visible = principal.authority_filter(permission)
        if visible is None or len(visible) != 1:
            raise PlanningInputInvalid("authority_id", "Name the Authority")
        return next(iter(visible))

    # --- Ranked list (9.5, 9.7) -------------------------------------------------------------

    def ranked_incidents(
        self, principal: Principal, *, authority_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> RankedIncidentList:
        """The Authority's open Incidents by descending Risk_Score, ties by earliest report (9.5)."""
        permission = RANKED_LIST_PERMISSION
        resource = ResourceRef(RANKED_LIST_RECORD_TYPE, authority_id or "own")
        self._access.require(principal, permission, resource)
        authority = self._authority(principal, permission, authority_id, resource)
        if limit < 1 or offset < 0:
            raise PlanningInputInvalid("limit" if limit < 1 else "offset", "Out of range")
        with self._factory() as session, session.begin():
            connection = session.connection()
            total = connection.execute(_RANKED_COUNT, {"authority_id": authority}).scalar_one()
            rows = connection.execute(_RANKED, {"authority_id": authority, "limit": limit, "offset": offset}).all()
        items = tuple(
            RankedIncident(
                rank=offset + n,
                incident_id=r.id,
                status=IncidentStatus(r.status),
                severity=None if r.severity is None else Severity(r.severity),
                risk_score=r.risk_score,
                risk_partial=bool(r.risk_partial),
                risk_missing_factors=_missing_factors(r.risk_missing_factors),
                risk_calculated_at=r.risk_calculated_at,
                risk_recalculation_pending=r.risk_stale_since is not None,
                reported_at=r.reported_at,
                longitude=r.longitude,
                latitude=r.latitude,
                work_package_id=r.work_package_id,
            )
            for n, r in enumerate(rows, start=1)
        )
        return RankedIncidentList(authority_id=authority, total=total, items=items)

    # --- Work packages (9.6, 9.8) -----------------------------------------------------------

    def create_work_package(
        self,
        principal: Principal,
        incident_ids: Sequence[UUID],
        distance_m: int | None,
        *,
        authority_id: str | None = None,
    ) -> WorkPackage:
        """Create a work package of the selected Incidents (9.6), or refuse it unchanged (9.8).

        Raises ``AccessDenied``, :class:`PlanningInputInvalid` (no single Authority),
        :class:`WorkPackageInvalid`, :class:`WorkPackageRejected` or ``AuditWriteError``.
        """
        permission = CREATE_PERMISSION
        resource = ResourceRef(WORK_PACKAGE_RECORD_TYPE, "new")
        self._access.require(principal, permission, resource)
        authority = self._authority(principal, permission, authority_id, resource)
        selection = validate_work_package_request(incident_ids, distance_m)
        distance = int(distance_m)  # validated: not None, 50-5,000
        package_id = uuid4()
        foreign: list[UUID] = []
        try:
            with audited_transaction(self._factory, self.audit) as tx:
                connection = tx.session.connection()
                ids = list(selection)
                locked = connection.execute(_LOCK_SELECTED, {"ids": ids}).all()
                memberships: dict[UUID, UUID] = {}
                for m in connection.execute(_OPEN_MEMBERSHIPS, {"ids": ids}):
                    memberships.setdefault(m.incident_id, m.work_package_id)
                found = {
                    r.id: SelectedIncident(
                        incident_id=r.id,
                        authority_id=r.authority_id,
                        status=IncidentStatus(r.status),
                        open_work_package_id=memberships.get(r.id),
                    )
                    for r in locked
                }
                own = [i for i, row in found.items() if row.authority_id == authority]
                far = [
                    FarPair(r.a_id, r.b_id, float(r.distance_m))
                    for r in connection.execute(_FAR_PAIRS, {"ids": own, "distance": distance})
                ]
                failures = work_package_failures(selection, authority, found, far)
                if failures:
                    foreign = [f.incident_id for f in failures if WorkPackageFailureReason.OTHER_AUTHORITY in f.reasons]
                    raise WorkPackageRejected(failures)
                now = self._now()
                connection.execute(
                    _INSERT_PACKAGE,
                    {
                        "id": package_id,
                        "authority_id": authority,
                        "status": WorkPackageStatus.OPEN.value,
                        "distance_m": distance,
                        "created_by": principal.subject,
                        "created_at": now,
                    },
                )
                connection.execute(
                    _INSERT_MEMBER,
                    [
                        {"package_id": package_id, "incident_id": incident_id, "position": n}
                        for n, incident_id in enumerate(selection, start=1)
                    ],
                )
                tx.record(
                    AuditRecord(
                        actor=principal.subject,
                        action_type=AuditActionType.CREATE,
                        record_type=WORK_PACKAGE_RECORD_TYPE,
                        record_id=str(package_id),
                        new_value={
                            "authority_id": authority,
                            "status": WorkPackageStatus.OPEN.value,
                            "distance_m": distance,
                            "incident_ids": [str(i) for i in selection],
                        },
                    )
                )
        except WorkPackageRejected:
            for incident_id in foreign:
                self._access.record_denial(
                    principal,
                    permission,
                    ResourceRef(INCIDENT_RECORD_TYPE, str(incident_id)),
                    DenialReason.OUTSIDE_AUTHORITY_SCOPE,
                )
            raise
        return WorkPackage(
            work_package_id=package_id,
            authority_id=authority,
            status=WorkPackageStatus.OPEN,
            distance_m=distance,
            created_by=principal.subject,
            created_at=now,
            closed_at=None,
            incident_ids=selection,
        )

    def work_package(self, principal: Principal, work_package_id: UUID) -> WorkPackage:
        """A work package and its members (``work_order:read`` for its Authority)."""
        permission = READ_PERMISSION
        resource = ResourceRef(WORK_PACKAGE_RECORD_TYPE, str(work_package_id))
        self._access.require(principal, permission, resource)
        with self._factory() as session, session.begin():
            package = load_work_package(session.connection(), work_package_id)
            if package is None:
                raise WorkPackageNotFound(work_package_id)
            scope = ResourceScope(authority_id=package.authority_id)
            self._access.authorize(principal, permission, ResourceRef(resource.record_type, resource.record_id, scope))
        return package


__all__ = [
    "MAX_WORK_PACKAGE_DISTANCE_M",
    "MAX_WORK_PACKAGE_INCIDENTS",
    "MIN_WORK_PACKAGE_DISTANCE_M",
    "MIN_WORK_PACKAGE_INCIDENTS",
    "PLANNING_OPEN_STATUSES",
    "REPORTED_AT_SQL",
    "FarPair",
    "PlanningError",
    "PlanningInputInvalid",
    "PlanningService",
    "RankedIncident",
    "RankedIncidentList",
    "SelectedIncident",
    "WorkPackage",
    "WorkPackageFailure",
    "WorkPackageFailureReason",
    "WorkPackageFieldError",
    "WorkPackageInvalid",
    "WorkPackageNotFound",
    "WorkPackageRejected",
    "WorkPackageRequest",
    "close_work_package",
    "load_work_package",
    "validate_work_package_request",
    "work_package_failures",
]
