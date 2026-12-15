"""Campaign definitions, participation, status transitions and creation notices (Requirements 2.1-2.10).

:class:`CampaignService` holds the logic; :mod:`roadfix_campaigns.api` and
:mod:`roadfix_campaigns.tasks` only call it. "Now" and "today" come from the Audit_Log clock
(SAST).

**Creation (2.1-2.4).** A War_Room_Operator (``campaign:create``) submits a definition. Every
failing field is reported together (:class:`CampaignRejected`, which also carries the values as
entered so they can be corrected) and no Campaign is created. Otherwise the Campaign, its scope
and targets are stored with status "scheduled" (start date after today) or "active", and the
creation is recorded in the Audit_Log, in one transaction.

**Creation notice (2.5).** In the same transaction one ``campaign_notification`` is queued for
every Authority that owns at least one Road_Segment within the scope: any Road_Segment for a
national scope, otherwise one whose geometry crosses the boundary polygon of a scope unit or of
a unit below it (touching a boundary only is not "within"). The rows are the outbox: delivery to
the pluggable :class:`CampaignNotifier`, addressed to the Authority's active Roads_Manager
accounts, is tried after commit and retried by the Beat sweep every minute until accepted, well
inside 15 minutes.

**Participation (2.6, 2.10).** A Roads_Manager (``campaign:participation:confirm``, own
Authority) confirms participation of the Authority. The confirmation is refused with
:class:`ParticipationRejected` and the participant list is unchanged when the Campaign is
closed (or its end date has passed) or when the Authority owns no Road_Segment within the scope.
Otherwise the Authority is recorded as a participant with the SAST confirmation date and the
confirmation is recorded in the Audit_Log. Confirming again changes nothing. The Campaign row is
locked ``FOR SHARE``, so a confirmation cannot interleave with the close.

**Status transitions (2.8, 2.9).** :meth:`CampaignService.advance_campaigns` (Beat, every
minute) moves each Campaign to :func:`~roadfix_campaigns.rules.due_status`: "scheduled" to
"active" from 00:00:00 SAST on the start date, and to "closed" from 00:00:00 SAST on the day
after the end date, so each transition lands within a minute or two of its boundary. Closing
freezes the Campaign Incidents (:func:`~roadfix_campaigns.inclusion.freeze_campaign_incidents`)
as they stood at 23:59:59 SAST on the end date and records ``metrics_frozen_at``; no Incident is
added afterwards. Each transition is recorded in the Audit_Log by the Campaign_Manager.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from pydantic import ValidationError
from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.clock import to_sast
from roadfix_common.domain import (
    CampaignInclusion,
    CampaignStatus,
    CampaignTargetMeasure,
    DomainModel,
    GeographicLevel,
    Role,
    Severity,
)
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_campaigns.inclusion import CampaignIncidentRef, campaign_incidents, freeze_campaign_incidents
from roadfix_campaigns.rules import (
    SCOPE_LEVELS,
    CampaignDefinitionIn,
    CampaignWindow,
    FieldError,
    campaign_window,
    definition_errors,
    due_status,
    initial_status,
    scope_level,
    submitted_values,
)

logger = logging.getLogger(__name__)

CAMPAIGN_ACTOR = "campaign_manager"
CAMPAIGN_RECORD_TYPE = "campaign"
PARTICIPANT_RECORD_TYPE = "campaign_participant"
DEFAULT_BATCH_SIZE = 100


# --- Errors -------------------------------------------------------------------------------------


class CampaignRejected(ValueError):
    """No Campaign was created; ``errors`` names each failing field and ``submitted`` holds the
    values as entered (2.4)."""

    def __init__(self, errors: Sequence[FieldError], submitted: Any = None) -> None:
        if not errors:
            raise ValueError("a rejected Campaign definition needs at least one error")
        self.errors = tuple(errors)
        self.submitted = submitted
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in self.errors))


class CampaignNotFound(LookupError):
    """No Campaign has the identifier."""


class AuthorityNotFound(LookupError):
    """No Authority has the identifier."""


class ParticipationRejectionReason(StrEnum):
    """Why a participation confirmation was refused (2.10)."""

    CAMPAIGN_CLOSED = "campaign closed"
    NO_ROAD_SEGMENT_IN_SCOPE = "no Road_Segment in scope"


class ParticipationRejected(ValueError):
    """The participation was not recorded and the participant list is unchanged (2.10)."""

    def __init__(self, reason: ParticipationRejectionReason, message: str) -> None:
        self.reason = reason
        self.message = message
        super().__init__(message)


def _field_path(loc: tuple[int | str, ...]) -> str:
    path = ""
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else str(part)
    return path or "body"


def parse_definition(payload: Any) -> CampaignDefinitionIn:
    """The request model, or :class:`CampaignRejected` naming each malformed field."""
    if isinstance(payload, CampaignDefinitionIn):
        return payload
    if not isinstance(payload, Mapping):
        raise CampaignRejected(
            [FieldError(field="body", message="The Campaign definition must be a JSON object.")], payload
        )
    try:
        return CampaignDefinitionIn.model_validate(payload)
    except ValidationError as exc:
        raise CampaignRejected(
            [FieldError(field=_field_path(tuple(e["loc"])), message=e["msg"]) for e in exc.errors()], payload
        ) from exc


# --- Models -------------------------------------------------------------------------------------


class CampaignScopeUnit(DomainModel):
    geographic_unit_id: str
    name: str
    level: GeographicLevel


class CampaignTarget(DomainModel):
    geographic_unit_id: str
    name: str
    level: GeographicLevel
    measure: CampaignTargetMeasure
    severity: Severity | None = None
    value: Decimal


class CampaignParticipant(DomainModel):
    campaign_id: UUID
    authority_id: str
    authority_name: str
    confirmed_on: date
    confirmed_at: datetime
    confirmed_by: str


class Campaign(DomainModel):
    campaign_id: UUID
    name: str
    status: CampaignStatus
    scope_level: GeographicLevel
    scope: tuple[CampaignScopeUnit, ...]
    start_date: date
    end_date: date
    starts_at: datetime
    """00:00:00 SAST on the start date."""
    ends_at: datetime
    """00:00:00 SAST on the day after the end date (exclusive)."""
    targets: tuple[CampaignTarget, ...]
    participants: tuple[CampaignParticipant, ...] = ()
    notified_authorities: tuple[str, ...] = ()
    """Authorities owning a Road_Segment in scope when the Campaign was created (2.5)."""
    created_at: datetime
    created_by: str
    activated_at: datetime | None = None
    closed_at: datetime | None = None
    metrics_frozen_at: datetime | None = None
    """23:59:59 SAST on the end date once closed: Campaign_Metrics stand as at this moment (2.8)."""

    @property
    def window(self) -> CampaignWindow:
        return CampaignWindow(starts_at=self.starts_at, ends_at=self.ends_at)


@dataclass(frozen=True, slots=True)
class CampaignNotification:
    """The creation notice of a Campaign for the Roads_Managers of one Authority (2.5)."""

    notification_id: int
    campaign_id: UUID
    campaign_name: str
    start_date: date
    end_date: date
    authority_id: str
    authority_name: str
    recipients: tuple[str, ...]
    """OIDC subjects of the Authority's active Roads_Manager accounts."""
    created_at: datetime

    @property
    def message(self) -> str:
        return (
            f"The Campaign '{self.campaign_name}' runs from {self.start_date} to {self.end_date} and covers Road_Segments"
            f" of {self.authority_name}. Confirm participation in the portal."
        )


@runtime_checkable
class CampaignNotifier(Protocol):
    """Delivers Campaign creation notices (the Notification_Service once task 14.3 provides it).

    Raise to leave the notice pending for the next sweep; ignore a repeated ``notification_id``
    (delivery is at least once).
    """

    def notify(self, notification: CampaignNotification) -> None: ...


class InMemoryCampaignNotifier:
    """Keeps delivered notices in :attr:`notifications`; the default and the test double."""

    def __init__(self) -> None:
        self.notifications: list[CampaignNotification] = []

    def notify(self, notification: CampaignNotification) -> None:
        self.notifications.append(notification)


@dataclass(frozen=True, slots=True)
class CampaignTransition:
    campaign_id: UUID
    previous: CampaignStatus
    status: CampaignStatus
    frozen_incidents: Mapping[CampaignInclusion, int] | None = None


@dataclass(frozen=True, slots=True)
class TransitionSweepResult:
    activated: int = 0
    closed: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class DeliverySweepResult:
    delivered: int = 0
    failed: int = 0


# --- SQL ----------------------------------------------------------------------------------------


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_NATIONAL = _literal(GeographicLevel.NATIONAL.value)
_CLOSED = _literal(CampaignStatus.CLOSED.value)
_SCHEDULED = _literal(CampaignStatus.SCHEDULED.value)

_UNIT_LEVELS = text("SELECT id, level FROM geographic_unit WHERE id = ANY(CAST(:ids AS text[]))")
_WITHIN_SCOPE = text(
    """
    SELECT g.id, g.id = ANY(CAST(:scope AS text[]))
                 OR EXISTS (SELECT 1 FROM geographic_closure c
                            WHERE c.ancestor_id = ANY(CAST(:scope AS text[])) AND c.descendant_id = g.id) AS within
    FROM geographic_unit g WHERE g.id = ANY(CAST(:ids AS text[]))
    """
)
_INSERT_CAMPAIGN = text(
    """
    INSERT INTO campaign (name, status, scope_level, start_date, end_date, starts_at, ends_at, created_at, created_by,
                          activated_at)
    VALUES (:name, :status, :level, :start_date, :end_date, :starts_at, :ends_at, :now, :actor, :activated_at)
    RETURNING id
    """
)
_INSERT_SCOPE = text(
    "INSERT INTO campaign_scope (campaign_id, scope_level, geographic_unit_id) VALUES (:campaign_id, :level, :unit)"
)
_INSERT_TARGET = text(
    "INSERT INTO campaign_target (campaign_id, geographic_unit_id, measure, severity, value)"
    " VALUES (:campaign_id, :unit, :measure, :severity, :value)"
)
SEGMENT_IN_SCOPE = f"""(c.scope_level = {_NATIONAL} OR EXISTS (
        SELECT 1 FROM campaign_scope cs
        JOIN geographic_closure gc ON gc.ancestor_id = cs.geographic_unit_id
        JOIN geographic_unit g ON g.id = gc.descendant_id
        WHERE cs.campaign_id = c.id AND g.boundary IS NOT NULL
          AND ST_Intersects(r.geometry, g.boundary) AND NOT ST_Touches(r.geometry, g.boundary)))"""
"""Road_Segment ``r`` lies (at least partly) within the geographic scope of Campaign ``c`` (2.5, 2.10)."""

_AUTHORITIES_IN_SCOPE = text(
    f"""
    SELECT a.id, a.name FROM authority a JOIN campaign c ON c.id = :campaign_id
    WHERE (CAST(:authority_id AS text) IS NULL OR a.id = :authority_id)
      AND EXISTS (SELECT 1 FROM road_segment r WHERE r.owner_authority_id = a.id AND {SEGMENT_IN_SCOPE})
    ORDER BY a.id
    """
)
_INSERT_NOTIFICATION = text(
    "INSERT INTO campaign_notification (campaign_id, authority_id, created_at) VALUES (:campaign_id, :authority_id, :now)"
    " ON CONFLICT (campaign_id, authority_id) DO NOTHING"
)
_CAMPAIGN_COLUMNS = (
    "id, name, status, scope_level, start_date, end_date, starts_at, ends_at, created_at, created_by, activated_at,"
    " closed_at, metrics_frozen_at"
)
_CAMPAIGN = text(f"SELECT {_CAMPAIGN_COLUMNS} FROM campaign WHERE id = :id")
_SHARE_CAMPAIGN = text(f"SELECT {_CAMPAIGN_COLUMNS} FROM campaign WHERE id = :id FOR SHARE")
_LOCK_CAMPAIGN = text(f"SELECT {_CAMPAIGN_COLUMNS} FROM campaign WHERE id = :id FOR UPDATE")
_CAMPAIGNS = text(
    f"SELECT {_CAMPAIGN_COLUMNS} FROM campaign WHERE CAST(:status AS text) IS NULL OR status = :status"
    " ORDER BY start_date DESC, created_at DESC, id"
)
_SCOPE = text(
    "SELECT s.geographic_unit_id, g.name, g.level FROM campaign_scope s JOIN geographic_unit g"
    " ON g.id = s.geographic_unit_id WHERE s.campaign_id = :id ORDER BY s.geographic_unit_id"
)
_TARGETS = text(
    "SELECT t.geographic_unit_id, g.name, g.level, t.measure, t.severity, t.value FROM campaign_target t"
    " JOIN geographic_unit g ON g.id = t.geographic_unit_id WHERE t.campaign_id = :id ORDER BY t.id"
)
_PARTICIPANTS = text(
    "SELECT p.campaign_id, p.authority_id, a.name AS authority_name, p.confirmed_on, p.confirmed_at, p.confirmed_by"
    " FROM campaign_participant p JOIN authority a ON a.id = p.authority_id"
    " WHERE p.campaign_id = :id ORDER BY p.confirmed_at, p.authority_id"
)
_PARTICIPANT = text(
    "SELECT p.campaign_id, p.authority_id, a.name AS authority_name, p.confirmed_on, p.confirmed_at, p.confirmed_by"
    " FROM campaign_participant p JOIN authority a ON a.id = p.authority_id"
    " WHERE p.campaign_id = :id AND p.authority_id = :authority_id"
)
_NOTIFIED = text("SELECT authority_id FROM campaign_notification WHERE campaign_id = :id ORDER BY authority_id")
_AUTHORITY = text("SELECT id, name FROM authority WHERE id = :id")
_INSERT_PARTICIPANT = text(
    "INSERT INTO campaign_participant (campaign_id, authority_id, confirmed_on, confirmed_at, confirmed_by)"
    " VALUES (:id, :authority_id, :on, :now, :actor)"
)
_DUE = text(
    f"""
    SELECT id FROM campaign
    WHERE status <> {_CLOSED} AND ((status = {_SCHEDULED} AND starts_at <= :now) OR ends_at <= :now)
    ORDER BY starts_at, id LIMIT :limit
    """
)
_ACTIVATE = text(
    f"UPDATE campaign SET status = {_literal(CampaignStatus.ACTIVE.value)}, activated_at = :now WHERE id = :id"
)
_CLOSE = text(
    f"UPDATE campaign SET status = {_CLOSED}, closed_at = :now, metrics_frozen_at = :frozen_at WHERE id = :id"
)
_UNDELIVERED = text(
    """
    SELECT n.id AS notification_id, n.campaign_id, n.authority_id, n.created_at, c.name AS campaign_name,
           c.start_date, c.end_date, a.name AS authority_name
    FROM campaign_notification n
    JOIN campaign c ON c.id = n.campaign_id
    JOIN authority a ON a.id = n.authority_id
    WHERE n.delivered_at IS NULL
    ORDER BY n.created_at, n.id LIMIT :limit
    FOR UPDATE OF n SKIP LOCKED
    """
)
_ROADS_MANAGERS = text(
    f"SELECT DISTINCT u.subject FROM user_role_binding b JOIN app_user u ON u.id = b.user_id"
    f" WHERE b.role = {_literal(Role.ROADS_MANAGER.value)} AND b.authority_id = :authority_id AND u.is_active"
    " ORDER BY u.subject"
)
_DELIVERED = text(
    "UPDATE campaign_notification SET delivered_at = :now, attempts = attempts + 1, last_error = NULL WHERE id = :id"
)
_DELIVERY_FAILED = text(
    "UPDATE campaign_notification SET attempts = attempts + 1, last_error = :error WHERE id = :id"
)


def _participant(row: Any) -> CampaignParticipant:
    return CampaignParticipant(
        campaign_id=row.campaign_id,
        authority_id=row.authority_id,
        authority_name=row.authority_name,
        confirmed_on=row.confirmed_on,
        confirmed_at=to_sast(row.confirmed_at),
        confirmed_by=row.confirmed_by,
    )


def _window(row: Any) -> CampaignWindow:
    return CampaignWindow(starts_at=to_sast(row.starts_at), ends_at=to_sast(row.ends_at))


def _optional(moment: datetime | None) -> datetime | None:
    return None if moment is None else to_sast(moment)


def authorities_in_scope(connection: Connection, campaign_id: UUID, authority_id: str | None = None) -> list[Any]:
    """``(id, name)`` of the Authorities owning at least one Road_Segment within the Campaign
    scope (2.5), optionally only ``authority_id``."""
    return connection.execute(_AUTHORITIES_IN_SCOPE, {"campaign_id": campaign_id, "authority_id": authority_id}).all()


def load_campaign(connection: Connection, campaign_id: UUID, row: Any = None) -> Campaign | None:
    """The Campaign with its scope, targets, participants and notified Authorities."""
    if row is None:
        row = connection.execute(_CAMPAIGN, {"id": campaign_id}).one_or_none()
        if row is None:
            return None
    params = {"id": row.id}
    return Campaign(
        campaign_id=row.id,
        name=row.name,
        status=CampaignStatus(row.status),
        scope_level=GeographicLevel(row.scope_level),
        scope=tuple(
            CampaignScopeUnit(geographic_unit_id=s.geographic_unit_id, name=s.name, level=GeographicLevel(s.level))
            for s in connection.execute(_SCOPE, params)
        ),
        start_date=row.start_date,
        end_date=row.end_date,
        starts_at=to_sast(row.starts_at),
        ends_at=to_sast(row.ends_at),
        targets=tuple(
            CampaignTarget(
                geographic_unit_id=t.geographic_unit_id,
                name=t.name,
                level=GeographicLevel(t.level),
                measure=CampaignTargetMeasure(t.measure),
                severity=None if t.severity is None else Severity(t.severity),
                value=t.value,
            )
            for t in connection.execute(_TARGETS, params)
        ),
        participants=tuple(_participant(p) for p in connection.execute(_PARTICIPANTS, params)),
        notified_authorities=tuple(connection.execute(_NOTIFIED, params).scalars()),
        created_at=to_sast(row.created_at),
        created_by=row.created_by,
        activated_at=_optional(row.activated_at),
        closed_at=_optional(row.closed_at),
        metrics_frozen_at=_optional(row.metrics_frozen_at),
    )


# --- Service ------------------------------------------------------------------------------------


class CampaignService:
    """Creates and administers Campaigns."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        notifier: CampaignNotifier | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        self._factory = factory
        self._access = access
        self.notifier: CampaignNotifier = notifier if notifier is not None else InMemoryCampaignNotifier()
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    def _authorize_read(self, principal: Principal, record_id: str) -> None:
        """War_Room_Operators and Roads_Managers may read Campaign definitions."""
        if principal.holds(Permission.CAMPAIGN_CREATE) or principal.holds(Permission.CAMPAIGN_PARTICIPATION_CONFIRM):
            return
        self._access.require(principal, Permission.CAMPAIGN_CREATE, ResourceRef(CAMPAIGN_RECORD_TYPE, record_id))

    # -- creation (2.1-2.5) ----------------------------------------------------------------------

    def create_campaign(self, principal: Principal, payload: Any) -> Campaign:
        """Create a Campaign from a War_Room_Operator's definition.

        Raises ``AccessDenied``, :class:`CampaignRejected` or ``AuditWriteError``.
        """
        resource = ResourceRef(CAMPAIGN_RECORD_TYPE, "new")
        self._access.require(principal, Permission.CAMPAIGN_CREATE, resource)
        self._access.authorize(principal, Permission.CAMPAIGN_CREATE, resource)
        definition = parse_definition(payload)
        scope = list(definition.scope or [])
        targets = list(definition.targets or [])
        target_units = sorted({t.geographic_unit_id for t in targets if t.geographic_unit_id is not None})
        with audited_transaction(self._factory, self.audit) as tx:
            connection = tx.session.connection()
            now = self.audit.clock.now()
            today = now.date()
            units = {
                row.id: GeographicLevel(row.level)
                for row in connection.execute(_UNIT_LEVELS, {"ids": sorted({*scope, *target_units})})
            }
            valid_scope = sorted({u for u in scope if units.get(u) in SCOPE_LEVELS})
            within = {
                row.id: row.within
                for row in connection.execute(_WITHIN_SCOPE, {"scope": valid_scope, "ids": target_units})
            }
            errors = definition_errors(definition, today, units, within)
            if errors:
                raise CampaignRejected(errors, submitted_values(payload))
            assert definition.name and definition.start_date and definition.end_date
            window = campaign_window(definition.start_date, definition.end_date)
            status = initial_status(definition.start_date, today)
            level = scope_level(scope, units)
            campaign_id = connection.execute(
                _INSERT_CAMPAIGN,
                {
                    "name": definition.name,
                    "status": status.value,
                    "level": level.value,
                    "start_date": definition.start_date,
                    "end_date": definition.end_date,
                    "starts_at": window.starts_at,
                    "ends_at": window.ends_at,
                    "now": now,
                    "actor": principal.subject,
                    "activated_at": None if status is CampaignStatus.SCHEDULED else now,
                },
            ).scalar_one()
            for unit in scope:
                connection.execute(_INSERT_SCOPE, {"campaign_id": campaign_id, "level": level.value, "unit": unit})
            for target in targets:
                assert target.measure is not None and target.value is not None
                connection.execute(
                    _INSERT_TARGET,
                    {
                        "campaign_id": campaign_id,
                        "unit": target.geographic_unit_id,
                        "measure": target.measure.value,
                        "severity": None if target.severity is None else target.severity.value,
                        "value": target.value,
                    },
                )
            notified = [row.id for row in authorities_in_scope(connection, campaign_id)]
            for authority_id in notified:
                connection.execute(_INSERT_NOTIFICATION, {"campaign_id": campaign_id, "authority_id": authority_id, "now": now})
            tx.record(
                AuditRecord(
                    actor=principal.subject,
                    action_type=AuditActionType.CREATE,
                    record_type=CAMPAIGN_RECORD_TYPE,
                    record_id=str(campaign_id),
                    new_value={
                        "name": definition.name,
                        "status": status.value,
                        "start_date": definition.start_date,
                        "end_date": definition.end_date,
                        "scope_level": level.value,
                        "scope": scope,
                        "targets": [t.model_dump(mode="json") for t in targets],
                        "notified_authorities": notified,
                    },
                )
            )
            campaign = load_campaign(connection, campaign_id)
            assert campaign is not None
        self._deliver_quietly()
        return campaign

    # -- reads -----------------------------------------------------------------------------------

    def campaign(self, principal: Principal, campaign_id: UUID) -> Campaign:
        """The Campaign definition, participants and status; :class:`CampaignNotFound` if none."""
        self._authorize_read(principal, str(campaign_id))
        with self._factory() as session:
            campaign = load_campaign(session.connection(), campaign_id)
        if campaign is None:
            raise CampaignNotFound(f"No Campaign has identifier {campaign_id}")
        return campaign

    def campaigns(self, principal: Principal, status: CampaignStatus | None = None) -> list[Campaign]:
        """Every Campaign, optionally of one status, latest start first."""
        self._authorize_read(principal, "all")
        with self._factory() as session:
            connection = session.connection()
            rows = connection.execute(_CAMPAIGNS, {"status": None if status is None else status.value}).all()
            return [c for row in rows if (c := load_campaign(connection, row.id, row)) is not None]

    def incidents(self, campaign_id: UUID) -> list[CampaignIncidentRef]:
        """The Campaign Incidents (2.7; frozen once closed, 2.8). For Platform components such as
        the dashboard aggregation worker; not an endpoint."""
        with self._factory() as session:
            return campaign_incidents(session.connection(), campaign_id)

    # -- participation (2.6, 2.10) ---------------------------------------------------------------

    def confirm_participation(self, principal: Principal, campaign_id: UUID, authority_id: str) -> CampaignParticipant:
        """Record the Roads_Manager's Authority as a Campaign participant.

        Raises ``AccessDenied``, :class:`CampaignNotFound`, :class:`AuthorityNotFound`,
        :class:`ParticipationRejected` or ``AuditWriteError``.
        """
        resource = ResourceRef(
            PARTICIPANT_RECORD_TYPE, f"{campaign_id}:{authority_id}", ResourceScope(authority_id=authority_id)
        )
        self._access.require(principal, Permission.CAMPAIGN_PARTICIPATION_CONFIRM, resource)
        self._access.authorize(principal, Permission.CAMPAIGN_PARTICIPATION_CONFIRM, resource)
        try:
            with audited_transaction(self._factory, self.audit) as tx:
                connection = tx.session.connection()
                now = self.audit.clock.now()
                row = connection.execute(_SHARE_CAMPAIGN, {"id": campaign_id}).one_or_none()
                if row is None:
                    raise CampaignNotFound(f"No Campaign has identifier {campaign_id}")
                authority = connection.execute(_AUTHORITY, {"id": authority_id}).one_or_none()
                if authority is None:
                    raise AuthorityNotFound(f"No Authority has identifier {authority_id}")
                if due_status(CampaignStatus(row.status), _window(row), now) is CampaignStatus.CLOSED:
                    raise ParticipationRejected(
                        ParticipationRejectionReason.CAMPAIGN_CLOSED,
                        f"The Campaign '{row.name}' is closed; participation can no longer be confirmed.",
                    )
                if not authorities_in_scope(connection, campaign_id, authority_id):
                    raise ParticipationRejected(
                        ParticipationRejectionReason.NO_ROAD_SEGMENT_IN_SCOPE,
                        f"{authority.name} owns no Road_Segment within the geographic scope of the Campaign"
                        f" '{row.name}'.",
                    )
                params = {"id": campaign_id, "authority_id": authority_id}
                existing = connection.execute(_PARTICIPANT, params).one_or_none()
                if existing is not None:
                    raise _Unchanged(_participant(existing))
                connection.execute(
                    _INSERT_PARTICIPANT, {**params, "on": now.date(), "now": now, "actor": principal.subject}
                )
                participant = _participant(connection.execute(_PARTICIPANT, params).one())
                tx.record(
                    AuditRecord(
                        actor=principal.subject,
                        action_type=AuditActionType.CREATE,
                        record_type=PARTICIPANT_RECORD_TYPE,
                        record_id=f"{campaign_id}:{authority_id}",
                        new_value={
                            "campaign_id": campaign_id,
                            "authority_id": authority_id,
                            "confirmed_on": participant.confirmed_on,
                            "campaign_status": row.status,
                        },
                    )
                )
        except _Unchanged as unchanged:
            assert unchanged.participant is not None
            return unchanged.participant
        return participant

    # -- status transitions (2.8, 2.9) -----------------------------------------------------------

    def advance_campaigns(self, limit: int | None = None) -> TransitionSweepResult:
        """Beat sweep: activate Campaigns whose start has come and close those whose end has passed."""
        now = self.audit.clock.now()
        with self._factory() as session:
            ids = session.execute(_DUE, {"now": now, "limit": limit or self._batch_size}).scalars().all()
        activated = closed = failed = 0
        for campaign_id in ids:
            try:
                transitions = self.advance_campaign(campaign_id)
            except Exception:
                logger.exception("status transition of Campaign %s failed; the next sweep retries", campaign_id)
                failed += 1
                continue
            activated += sum(1 for t in transitions if t.status is CampaignStatus.ACTIVE)
            closed += sum(1 for t in transitions if t.status is CampaignStatus.CLOSED)
        return TransitionSweepResult(activated=activated, closed=closed, failed=failed)

    def advance_campaign(self, campaign_id: UUID) -> tuple[CampaignTransition, ...]:
        """Move one Campaign to its due status; returns the transitions made (none if up to date)."""
        try:
            with audited_transaction(self._factory, self.audit) as tx:
                connection = tx.session.connection()
                now = self.audit.clock.now()
                row = connection.execute(_LOCK_CAMPAIGN, {"id": campaign_id}).one_or_none()
                if row is None:
                    raise CampaignNotFound(f"No Campaign has identifier {campaign_id}")
                current = CampaignStatus(row.status)
                window = _window(row)
                target = due_status(current, window, now)
                if target is current:
                    raise _Unchanged(None)
                transitions: list[CampaignTransition] = []
                if current is CampaignStatus.SCHEDULED:
                    connection.execute(_ACTIVATE, {"id": campaign_id, "now": now})
                    transitions.append(CampaignTransition(campaign_id, current, CampaignStatus.ACTIVE))
                    self._record_transition(tx, campaign_id, current, CampaignStatus.ACTIVE, {"activated_at": now})
                if target is CampaignStatus.CLOSED:
                    frozen_at = window.metrics_frozen_at
                    counts = freeze_campaign_incidents(connection, campaign_id, frozen_at)
                    connection.execute(_CLOSE, {"id": campaign_id, "now": now, "frozen_at": frozen_at})
                    transitions.append(
                        CampaignTransition(campaign_id, CampaignStatus.ACTIVE, CampaignStatus.CLOSED, counts)
                    )
                    self._record_transition(
                        tx,
                        campaign_id,
                        CampaignStatus.ACTIVE,
                        CampaignStatus.CLOSED,
                        {
                            "closed_at": now,
                            "metrics_frozen_at": frozen_at,
                            "campaign_incidents": {reason.value: n for reason, n in counts.items()},
                        },
                    )
        except _Unchanged:
            return ()
        return tuple(transitions)

    @staticmethod
    def _record_transition(
        tx: Any, campaign_id: UUID, previous: CampaignStatus, status: CampaignStatus, details: dict[str, Any]
    ) -> None:
        tx.record(
            AuditRecord(
                actor=CAMPAIGN_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=CAMPAIGN_RECORD_TYPE,
                record_id=str(campaign_id),
                previous_value={"status": previous.value},
                new_value={"status": status.value, **details},
            )
        )

    # -- creation notices (2.5) ------------------------------------------------------------------

    def deliver_notifications(self) -> DeliverySweepResult:
        """Hand each undelivered creation notice to the notifier; a refused one stays pending."""
        delivered = failed = 0
        while True:
            with self._factory() as session, session.begin():
                connection = session.connection()
                rows = connection.execute(_UNDELIVERED, {"limit": self._batch_size}).all()
                for row in rows:
                    notification = CampaignNotification(
                        notification_id=row.notification_id,
                        campaign_id=row.campaign_id,
                        campaign_name=row.campaign_name,
                        start_date=row.start_date,
                        end_date=row.end_date,
                        authority_id=row.authority_id,
                        authority_name=row.authority_name,
                        recipients=tuple(
                            connection.execute(_ROADS_MANAGERS, {"authority_id": row.authority_id}).scalars()
                        ),
                        created_at=to_sast(row.created_at),
                    )
                    try:
                        self.notifier.notify(notification)
                    except Exception as exc:
                        logger.warning("campaign notification %s not delivered", row.notification_id, exc_info=True)
                        connection.execute(
                            _DELIVERY_FAILED, {"id": row.notification_id, "error": f"{type(exc).__name__}: {exc}"[:500]}
                        )
                        failed += 1
                        continue
                    connection.execute(_DELIVERED, {"id": row.notification_id, "now": self.audit.clock.now()})
                    delivered += 1
            # A failed row stays undelivered; stop rather than retry it in this run.
            if len(rows) < self._batch_size or failed:
                break
        return DeliverySweepResult(delivered=delivered, failed=failed)

    def _deliver_quietly(self) -> None:
        try:
            self.deliver_notifications()
        except Exception:
            logger.exception("campaign notification delivery failed; the sweep will retry")


class _Unchanged(Exception):
    """Rolls back a transaction that found nothing to change."""

    def __init__(self, participant: CampaignParticipant | None) -> None:
        super().__init__()
        self.participant = participant


__all__ = [
    "CAMPAIGN_ACTOR",
    "CAMPAIGN_RECORD_TYPE",
    "PARTICIPANT_RECORD_TYPE",
    "SEGMENT_IN_SCOPE",
    "AuthorityNotFound",
    "Campaign",
    "CampaignNotFound",
    "CampaignNotification",
    "CampaignNotifier",
    "CampaignParticipant",
    "CampaignRejected",
    "CampaignScopeUnit",
    "CampaignService",
    "CampaignTarget",
    "CampaignTransition",
    "DeliverySweepResult",
    "InMemoryCampaignNotifier",
    "ParticipationRejected",
    "ParticipationRejectionReason",
    "TransitionSweepResult",
    "authorities_in_scope",
    "load_campaign",
    "parse_definition",
]
