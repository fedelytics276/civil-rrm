"""Risk_Engine: calculates and keeps current the Risk_Score of verified Incidents
(Requirements 9.1-9.4, 9.7).

:class:`RiskEngine` holds the logic; :mod:`roadfix_risk.tasks` (Celery Beat and the status-change
subscriber) only calls it. "Now" comes from the Audit_Log clock (an injectable
:class:`~roadfix_common.clock.Clock`). The formula is in :mod:`roadfix_risk.score`.

**Scored Incidents.** Incidents with status verified, assigned or scheduled
(:data:`~roadfix_common.domain.RISK_SCORED_STATUSES`). A repaired, closed or rejected Incident
keeps the score it last had.

**Inputs (9.1).**

* Severity: ``incident.severity``.
* Traffic volume, road class, speed limit: the matched Road_Segment's ``properties``
  ``traffic_volume_aadt``, ``road_class`` (1-5, ``R1``-``R5`` or ``U1``-``U5``) and
  ``speed_limit_kmh``. Unavailable when the Incident has no matched Road_Segment or the value is
  absent or invalid.
* Proximity to schools, clinics and freight routes: ``proximity_feature`` rows of the kind
  within the proximity distance of the Incident location (metres on the geography). If none is
  found, the factor is absent (0) when the location lies inside the ``coverage`` of a
  ``proximity_dataset`` of that kind, else unavailable.
* Damage/accident Reports: linked Reports with ``report.damage_or_accident``.

**Weights (9.2).** The current Risk_Score weights and proximity distance of the Incident's
owning Authority, else the Platform defaults (unconfigured values, or an Incident not yet
assigned to an Authority). Requirement 18.5 does not freeze weights on in-flight Incidents, and
9.4 requires recalculation when a weight changes, so the current configuration applies.

**Partial (9.7).** An unavailable input contributes 0 and is listed in
``incident.risk_missing_factors``; ``incident.risk_partial`` is then true.

**Recalculation within 15 minutes (9.1, 9.4).** Database triggers (Alembic ``0010``) set
``incident.risk_stale_since`` in the same transaction as any change to an input or weight:
verification and other status changes, Severity, Authority, matched Road_Segment, location,
Road_Segment properties, proximity data, damage/accident Reports and Authority weights or
proximity distance. Two paths clear it:

* event-driven: :meth:`RiskEngine.on_status_changed` scores an Incident as soon as it is
  verified, assigned or scheduled;
* :meth:`RiskEngine.recalculate_stale` (Celery Beat, every 60 s) recalculates every marked
  Incident, so a lost event or a non-status change is picked up within a minute.

A recalculation whose inputs, weights and result are unchanged only clears the mark. Otherwise
the Incident's Risk_Score columns and an Audit_Log entry with the previous and new Risk_Score
are written in one transaction. Rows are locked ``FOR UPDATE`` (sweeps ``SKIP LOCKED``), so a
change committed while a score is calculated marks the Incident again and is picked up next.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, canonical_json
from roadfix_common.config import (
    AuthorityConfigValues,
    EffectiveConfig,
    RiskFactor,
    load_config,
    resolve,
)
from roadfix_common.domain import (
    RISK_SCORED_STATUSES,
    IncidentStatus,
    ProximityFeatureKind,
    Severity,
)
from roadfix_common.events import IncidentStatusChanged
from sqlalchemy import Connection, Row, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_risk.score import RiskInputs, RiskScore, calculate_risk_score, road_inputs

logger = logging.getLogger(__name__)

RISK_ACTOR = "risk_engine"
INCIDENT_RECORD_TYPE = "incident"
RECALCULATION_DEADLINE = timedelta(minutes=15)
"""Requirements 9.1 and 9.4: a Risk_Score within 15 minutes of verification or of a change."""
DEFAULT_BATCH_SIZE = 200

PROXIMITY_FACTORS: Mapping[ProximityFeatureKind, RiskFactor] = {
    ProximityFeatureKind.SCHOOL: RiskFactor.PROXIMITY_SCHOOLS,
    ProximityFeatureKind.CLINIC: RiskFactor.PROXIMITY_CLINICS,
    ProximityFeatureKind.FREIGHT_ROUTE: RiskFactor.PROXIMITY_FREIGHT_ROUTES,
}

_LOCK_INCIDENT = text(
    """
    SELECT i.id, i.status, i.severity, i.authority_id, i.risk_score, i.risk_missing_factors,
           i.risk_factors, i.risk_partial, rs.properties AS road_properties,
           (SELECT count(*) FROM report r WHERE r.incident_id = i.id AND r.damage_or_accident) AS damage_reports
    FROM incident i
    LEFT JOIN road_segment rs ON rs.id = i.road_segment_id
    WHERE i.id = :id
    FOR UPDATE OF i
    """
)

_PROXIMITY = text(
    """
    SELECT k.kind,
           EXISTS (SELECT 1 FROM proximity_feature f
                   WHERE f.kind = k.kind
                     AND ST_DWithin(f.geometry::geography, i.location::geography, :distance)) AS present,
           EXISTS (SELECT 1 FROM proximity_dataset d
                   WHERE d.kind = k.kind AND ST_Covers(d.coverage, i.location)) AS covered
    FROM incident i CROSS JOIN unnest(CAST(:kinds AS text[])) AS k(kind)
    WHERE i.id = :id
    """
)

_LOCK_STALE = text(
    """
    SELECT i.id FROM incident i
    WHERE i.risk_stale_since IS NOT NULL
      AND NOT (i.id = ANY(CAST(:seen AS uuid[])))
    ORDER BY i.risk_stale_since, i.id
    LIMIT :limit
    FOR UPDATE OF i SKIP LOCKED
    """
)

_CLEAR_STALE = text("UPDATE incident SET risk_stale_since = NULL WHERE id = :id")

_STORE_SCORE = text(
    """
    UPDATE incident
    SET risk_score = :score, risk_missing_factors = CAST(:missing AS text[]),
        risk_factors = CAST(:factors AS jsonb), risk_calculated_at = :now, risk_stale_since = NULL
    WHERE id = :id
    """
)


# --- Results and errors -------------------------------------------------------------------------


@dataclass(frozen=True)
class RiskAssessment:
    """The Risk_Score of one Incident after a calculation."""

    incident_id: UUID
    scored: bool
    """Whether the Incident's status is scored (verified, assigned or scheduled)."""
    risk_score: int | None
    missing_factors: tuple[RiskFactor, ...]
    changed: bool
    """Whether the stored Risk_Score, its inputs or weights changed (and were audited)."""

    @property
    def partial(self) -> bool:
        return bool(self.missing_factors)


@dataclass(frozen=True)
class RiskSweepResult:
    recalculated: int
    changed: int


class RiskEngineError(Exception):
    """Base of the Risk_Engine's errors."""


class IncidentNotFound(RiskEngineError, LookupError):
    def __init__(self, incident_id: UUID) -> None:
        super().__init__(f"Incident {incident_id} does not exist")
        self.incident_id = incident_id


# --- Engine -------------------------------------------------------------------------------------


def _json_factors(inputs: RiskInputs, config: EffectiveConfig) -> dict[str, Any]:
    """What a score was calculated from; a change here is a change of input or weight (9.4)."""
    return {
        "inputs": inputs.to_json(),
        "weights": {f.value: int(config.risk_weights.get(f, 0)) for f in RiskFactor},
        "proximity_distance_m": config.proximity_distance_m,
    }


class RiskEngine:
    """Calculates, stores and audits Risk_Scores; recalculates marked Incidents."""

    def __init__(
        self, factory: sessionmaker[Session], audit: AuditLog | None = None, *, batch_size: int = DEFAULT_BATCH_SIZE
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._factory = factory
        self.audit = audit if audit is not None else AuditLog()
        self._batch_size = batch_size

    def _now(self) -> datetime:
        return self.audit.clock.now()

    def calculate(self, incident_id: UUID) -> RiskAssessment:
        """Calculate the Risk_Score of one Incident now; raises :class:`IncidentNotFound`."""
        with self._factory() as session, session.begin():
            return self._recalculate(session.connection(), incident_id, self._now())

    def recalculate_stale(self) -> RiskSweepResult:
        """Recalculate every Incident whose inputs or weights changed (Beat, every 60 s)."""
        recalculated = changed = 0
        seen: list[UUID] = []
        while True:
            with self._factory() as session, session.begin():
                connection = session.connection()
                now = self._now()
                ids = connection.execute(_LOCK_STALE, {"seen": seen, "limit": self._batch_size}).scalars().all()
                for incident_id in ids:
                    seen.append(incident_id)
                    result = self._recalculate(connection, incident_id, now)
                    recalculated += int(result.scored)
                    changed += int(result.changed)
            if len(ids) < self._batch_size:
                break
        return RiskSweepResult(recalculated=recalculated, changed=changed)

    def on_status_changed(self, event: IncidentStatusChanged) -> None:
        """Score an Incident as soon as it is verified, routed or scheduled (9.1)."""
        if event.new_status in RISK_SCORED_STATUSES:
            self.calculate(event.incident_id)

    # --- Internals --------------------------------------------------------------------------

    @staticmethod
    def _config(connection: Connection, authority_id: str | None) -> EffectiveConfig:
        if authority_id is None:
            return resolve(AuthorityConfigValues())
        return load_config(connection, authority_id).effective

    @staticmethod
    def _proximity(connection: Connection, incident_id: UUID, distance_m: int) -> dict[ProximityFeatureKind, bool | None]:
        rows = connection.execute(
            _PROXIMITY, {"id": incident_id, "distance": distance_m, "kinds": [k.value for k in ProximityFeatureKind]}
        ).all()
        found: dict[ProximityFeatureKind, bool | None] = {}
        for row in rows:
            found[ProximityFeatureKind(row.kind)] = True if row.present else (False if row.covered else None)
        return found

    def inputs_of(self, connection: Connection, row: Row[Any], config: EffectiveConfig) -> RiskInputs:
        traffic, road_class, speed = road_inputs(row.road_properties)
        near = self._proximity(connection, row.id, config.proximity_distance_m)
        return RiskInputs(
            severity=Severity(row.severity),
            traffic_volume_aadt=traffic,
            road_class=road_class,
            speed_limit_kmh=speed,
            near_school=near.get(ProximityFeatureKind.SCHOOL),
            near_clinic=near.get(ProximityFeatureKind.CLINIC),
            near_freight_route=near.get(ProximityFeatureKind.FREIGHT_ROUTE),
            damage_reports=int(row.damage_reports),
        )

    def _recalculate(self, connection: Connection, incident_id: UUID, now: datetime) -> RiskAssessment:
        row = connection.execute(_LOCK_INCIDENT, {"id": incident_id}).one_or_none()
        if row is None:
            raise IncidentNotFound(incident_id)
        previous_missing = tuple(RiskFactor(f) for f in row.risk_missing_factors or ())
        if IncidentStatus(row.status) not in RISK_SCORED_STATUSES or row.severity is None:
            connection.execute(_CLEAR_STALE, {"id": incident_id})
            return RiskAssessment(incident_id, False, row.risk_score, previous_missing, changed=False)
        config = self._config(connection, row.authority_id)
        inputs = self.inputs_of(connection, row, config)
        result: RiskScore = calculate_risk_score(inputs, config.risk_weights)
        factors = _json_factors(inputs, config)
        changed = (
            row.risk_score != result.score
            or previous_missing != result.missing_factors
            or row.risk_factors != factors
        )
        if not changed:
            connection.execute(_CLEAR_STALE, {"id": incident_id})
            return RiskAssessment(incident_id, True, result.score, result.missing_factors, changed=False)
        missing = [f.value for f in result.missing_factors]
        connection.execute(
            _STORE_SCORE,
            {
                "id": incident_id,
                "score": result.score,
                "missing": missing,
                "factors": canonical_json(factors),
                "now": now,
            },
        )
        self.audit.append(
            connection,
            AuditRecord(
                actor=RISK_ACTOR,
                action_type=AuditActionType.CHANGE,
                record_type=INCIDENT_RECORD_TYPE,
                record_id=str(incident_id),
                previous_value={
                    "risk_score": row.risk_score,
                    "risk_partial": row.risk_partial,
                    "risk_missing_factors": None if row.risk_missing_factors is None else list(row.risk_missing_factors),
                },
                new_value={
                    "risk_score": result.score,
                    "risk_partial": result.partial,
                    "risk_missing_factors": missing,
                    "risk_factors": factors,
                    "risk_calculated_at": now,
                    "authority_id": row.authority_id,
                    "status": row.status,
                },
            ),
        )
        return RiskAssessment(incident_id, True, result.score, result.missing_factors, changed=True)

