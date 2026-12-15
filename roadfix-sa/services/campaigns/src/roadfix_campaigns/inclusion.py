"""The Campaign Incident rule (Requirement 2.7) and the freeze at close (Requirement 2.8).

While a Campaign is "active" its Campaign Incidents are every Incident located within the
geographic scope that either

* had a status other than "closed" or "rejected" at 00:00:00 SAST on the start date
  (:attr:`~roadfix_common.domain.CampaignInclusion.OPEN_AT_START`), or
* was reported (``incident.created_at``) from 00:00:00 SAST on the start date up to 23:59:59
  SAST on the end date (:attr:`~roadfix_common.domain.CampaignInclusion.REPORTED_DURING_CAMPAIGN`).

"Located within the scope" means the Incident's Settlement_Area lies below a scope unit in
``geographic_closure`` (for a District, through its Local Municipalities). An unlocated
Incident has no Settlement_Area and is never a Campaign Incident (1.6). The status at the
start comes from ``incident_status_history`` (revision 0016).

A "scheduled" Campaign has no Campaign Incidents. When a Campaign closes,
:func:`freeze_campaign_incidents` stores its Campaign Incidents in ``campaign_incident`` with
their status, Severity and Geographic_Units as they stood at the end of the end date; from
then on they are read from that table and no Incident is added (2.8).

The same rule is available as a pure function (:func:`campaign_inclusion`), as SQL over the
aliases ``c`` (``campaign``) and ``i`` (``incident``) (:data:`INCLUSION_EXPRESSION`,
:data:`INCLUSION_CONDITION`) for the dashboard aggregation worker and the metrics API, and as
queries on a connection (:func:`campaign_incidents`, :func:`campaigns_including`).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from roadfix_common.clock import to_sast
from roadfix_common.domain import CampaignInclusion, CampaignStatus, DomainModel, IncidentStatus, Severity
from sqlalchemy import Connection, text

TERMINAL_STATUSES: frozenset[IncidentStatus] = frozenset({IncidentStatus.CLOSED, IncidentStatus.REJECTED})


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_TERMINAL = ", ".join(_literal(s.value) for s in IncidentStatus if s in TERMINAL_STATUSES)
_ACTIVE = _literal(CampaignStatus.ACTIVE.value)
_CLOSED = _literal(CampaignStatus.CLOSED.value)
_OPEN_AT_START = _literal(CampaignInclusion.OPEN_AT_START.value)
_REPORTED = _literal(CampaignInclusion.REPORTED_DURING_CAMPAIGN.value)


def campaign_inclusion(
    *,
    starts_at: datetime,
    ends_at: datetime,
    located_in_scope: bool,
    reported_at: datetime,
    status_at_start: IncidentStatus | None,
) -> CampaignInclusion | None:
    """Why an Incident is a Campaign Incident of an active Campaign, or ``None`` (2.7).

    ``ends_at`` is exclusive (00:00:00 SAST after the end date); ``status_at_start`` is the
    Incident status at ``starts_at``, ``None`` if the Incident did not exist yet.
    """
    reported = to_sast(reported_at)
    if not located_in_scope or reported >= ends_at:
        return None
    if reported >= starts_at:
        return CampaignInclusion.REPORTED_DURING_CAMPAIGN
    if status_at_start is not None and status_at_start not in TERMINAL_STATUSES:
        return CampaignInclusion.OPEN_AT_START
    return None


# --- SQL ----------------------------------------------------------------------------------------

IN_SCOPE_CONDITION = """EXISTS (
        SELECT 1 FROM campaign_scope cs JOIN geographic_closure gc ON gc.ancestor_id = cs.geographic_unit_id
        WHERE cs.campaign_id = c.id AND gc.descendant_id = i.settlement_area_id)"""
"""Incident ``i`` is located within the geographic scope of Campaign ``c``."""

STATUS_AT_START = """(
        SELECT h.status FROM incident_status_history h
        WHERE h.incident_id = i.id AND h.changed_at <= c.starts_at
        ORDER BY h.changed_at DESC, h.id DESC LIMIT 1)"""
"""Status of Incident ``i`` at 00:00:00 SAST on the start date of Campaign ``c`` (NULL: not yet created)."""

INCLUSION_EXPRESSION = f"""CASE
        WHEN i.settlement_area_id IS NULL OR i.created_at >= c.ends_at OR NOT {IN_SCOPE_CONDITION} THEN NULL
        WHEN i.created_at >= c.starts_at THEN {_REPORTED}
        WHEN {STATUS_AT_START} NOT IN ({_TERMINAL}) THEN {_OPEN_AT_START}
    END"""
"""The :class:`CampaignInclusion` of Incident ``i`` in Campaign ``c`` under the rule of 2.7, or NULL.

Apply it to active Campaigns; for a closed Campaign read ``campaign_incident``.
"""

INCLUSION_CONDITION = f"""(i.settlement_area_id IS NOT NULL AND i.created_at < c.ends_at AND {IN_SCOPE_CONDITION}
        AND (i.created_at >= c.starts_at OR {STATUS_AT_START} NOT IN ({_TERMINAL})))"""
"""Incident ``i`` is a Campaign Incident of Campaign ``c`` under the rule of 2.7."""

_LIVE = text(
    f"""
    SELECT i.id AS incident_id, {INCLUSION_EXPRESSION} AS inclusion
    FROM campaign c JOIN incident i ON {INCLUSION_CONDITION}
    WHERE c.id = :campaign_id AND c.status = {_ACTIVE}
    ORDER BY i.created_at, i.id
    """
)
_FROZEN = text(
    "SELECT incident_id, inclusion FROM campaign_incident WHERE campaign_id = :campaign_id"
    " ORDER BY reported_at, incident_id"
)
_INCLUDING = text(
    f"""
    SELECT c.id FROM campaign c JOIN incident i ON i.id = :incident_id
    WHERE c.status = {_ACTIVE} AND {INCLUSION_CONDITION}
    UNION
    SELECT ci.campaign_id FROM campaign_incident ci JOIN campaign c ON c.id = ci.campaign_id
    WHERE ci.incident_id = :incident_id AND c.status = {_CLOSED}
    ORDER BY 1
    """
)
_STATUS = text("SELECT status FROM campaign WHERE id = :campaign_id")
_FREEZE = text(
    f"""
    INSERT INTO campaign_incident (campaign_id, incident_id, inclusion, status, severity, province_id,
                                   municipality_id, settlement_area_id, authority_id, reported_at, frozen_at)
    SELECT c.id, i.id, {INCLUSION_EXPRESSION}, COALESCE(h.status, i.status),
           CASE WHEN h.status IS NULL THEN i.severity ELSE h.severity END,
           i.province_id, i.municipality_id, i.settlement_area_id, i.authority_id, i.created_at, :frozen_at
    FROM campaign c
    JOIN incident i ON {INCLUSION_CONDITION}
    LEFT JOIN LATERAL (
        SELECT sh.status, sh.severity FROM incident_status_history sh
        WHERE sh.incident_id = i.id AND sh.changed_at < c.ends_at
        ORDER BY sh.changed_at DESC, sh.id DESC LIMIT 1
    ) h ON true
    WHERE c.id = :campaign_id
    ON CONFLICT (campaign_id, incident_id) DO NOTHING
    """
)
_FROZEN_COUNTS = text(
    "SELECT inclusion, count(*) AS n FROM campaign_incident WHERE campaign_id = :campaign_id GROUP BY inclusion"
)


class CampaignIncidentRef(DomainModel):
    incident_id: UUID
    inclusion: CampaignInclusion


class FrozenIncident(DomainModel):
    """A Campaign Incident of a closed Campaign as it stood at 23:59:59 SAST on the end date (2.8)."""

    incident_id: UUID
    inclusion: CampaignInclusion
    status: IncidentStatus
    severity: Severity | None
    province_id: str
    municipality_id: str
    settlement_area_id: str
    authority_id: str | None
    reported_at: datetime
    frozen_at: datetime


def campaign_incidents(connection: Connection, campaign_id: UUID) -> list[CampaignIncidentRef]:
    """The Campaign Incidents: evaluated live while active, frozen once closed, none while scheduled."""
    status = connection.execute(_STATUS, {"campaign_id": campaign_id}).scalar_one_or_none()
    if status is None or status == CampaignStatus.SCHEDULED.value:
        return []
    query = _FROZEN if status == CampaignStatus.CLOSED.value else _LIVE
    return [
        CampaignIncidentRef(incident_id=row.incident_id, inclusion=CampaignInclusion(row.inclusion))
        for row in connection.execute(query, {"campaign_id": campaign_id})
    ]


def campaigns_including(connection: Connection, incident_id: UUID) -> list[UUID]:
    """The active and closed Campaigns that include the Incident, ordered by id."""
    return list(connection.execute(_INCLUDING, {"incident_id": incident_id}).scalars())


def freeze_campaign_incidents(connection: Connection, campaign_id: UUID, frozen_at: datetime) -> dict[CampaignInclusion, int]:
    """Store the Campaign Incidents of a closing Campaign with their state at the end of the end
    date; returns the frozen count per inclusion reason. Idempotent."""
    connection.execute(_FREEZE, {"campaign_id": campaign_id, "frozen_at": frozen_at})
    counts = {CampaignInclusion(r.inclusion): r.n for r in connection.execute(_FROZEN_COUNTS, {"campaign_id": campaign_id})}
    return {reason: counts.get(reason, 0) for reason in CampaignInclusion}


def frozen_incidents(connection: Connection, campaign_id: UUID) -> Sequence[FrozenIncident]:
    """The frozen Campaign Incidents of a closed Campaign (empty before it closes)."""
    rows = connection.execute(
        text(
            "SELECT incident_id, inclusion, status, severity, province_id, municipality_id, settlement_area_id,"
            " authority_id, reported_at, frozen_at FROM campaign_incident WHERE campaign_id = :campaign_id"
            " ORDER BY reported_at, incident_id"
        ),
        {"campaign_id": campaign_id},
    )
    return [
        FrozenIncident(
            incident_id=r.incident_id,
            inclusion=CampaignInclusion(r.inclusion),
            status=IncidentStatus(r.status),
            severity=None if r.severity is None else Severity(r.severity),
            province_id=r.province_id,
            municipality_id=r.municipality_id,
            settlement_area_id=r.settlement_area_id,
            authority_id=r.authority_id,
            reported_at=to_sast(r.reported_at),
            frozen_at=to_sast(r.frozen_at),
        )
        for r in rows
    ]


__all__ = [
    "INCLUSION_CONDITION",
    "INCLUSION_EXPRESSION",
    "IN_SCOPE_CONDITION",
    "STATUS_AT_START",
    "TERMINAL_STATUSES",
    "CampaignIncidentRef",
    "FrozenIncident",
    "campaign_inclusion",
    "campaign_incidents",
    "campaigns_including",
    "freeze_campaign_incidents",
    "frozen_incidents",
]
