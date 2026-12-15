"""Point-in-polygon geographic assignment of Incidents (Requirements 1.4, 1.5).

:func:`locate_incidents` runs ``ST_Contains`` against the boundaries of every Metro and Local
Municipality and against each matched Municipality's urban boundary. District Municipalities
are not matched: their area is covered by their Local Municipalities, and an Incident is
assigned to a Metro or Local Municipality. A point on a boundary line is not *inside* it
(``ST_Contains`` semantics).

:func:`decide_assignment` turns the matches into the assignment: exactly one Municipality
gives that Municipality, its parent Province and its Urban Settlement_Area if the point is
inside the urban boundary, else its Rural one. No match, or more than one, leaves the
assignment empty and flags the Incident unlocated.

The same statement reads the current *boundary version*: the id of the latest
``geographic_unit`` Audit_Log entry, written in the transaction of every boundary load that
added, changed or removed a Geographic_Unit (0 before any load). Reading both in one
statement means the version always describes the boundaries the decision was made against.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from roadfix_common.domain import GeographicLevel, MunicipalityType, SettlementArea

GEOGRAPHIC_UNIT_RECORD_TYPE = "geographic_unit"
"""``record_type`` of the Audit_Log entries a boundary load writes (see ``roadfix_geo_io.importer``)."""


class UnlocatedCause(StrEnum):
    """Why an Incident could not be placed in one Municipality (Requirement 1.5)."""

    OUTSIDE_EVERY_MUNICIPALITY = "outside every municipality boundary"
    MULTIPLE_MUNICIPALITIES = "inside more than one municipality boundary"


@dataclass(frozen=True, slots=True)
class MunicipalityMatch:
    """A Metro or Local Municipality whose boundary contains the Incident location."""

    municipality_id: str
    province_id: str
    in_urban_boundary: bool
    urban_settlement_area_id: str | None
    rural_settlement_area_id: str | None


@dataclass(frozen=True, slots=True)
class GeographicAssignment:
    """An Incident's Province, Municipality and Settlement_Area, or the unlocated flag."""

    province_id: str | None = None
    municipality_id: str | None = None
    settlement_area_id: str | None = None
    settlement_area: SettlementArea | None = None
    unlocated_cause: UnlocatedCause | None = None
    candidate_municipality_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        ids = (self.province_id, self.municipality_id, self.settlement_area_id)
        if self.unlocated_cause is None:
            if any(i is None for i in ids) or self.settlement_area is None:
                raise ValueError("a located Incident needs a Province, Municipality and Settlement_Area")
        elif any(i is not None for i in ids) or self.settlement_area is not None:
            raise ValueError("an unlocated Incident has an empty assignment")

    @classmethod
    def unlocated(cls, cause: UnlocatedCause, candidates: Iterable[str] = ()) -> GeographicAssignment:
        return cls(unlocated_cause=cause, candidate_municipality_ids=tuple(sorted(candidates)))

    @property
    def is_unlocated(self) -> bool:
        return self.unlocated_cause is not None

    def units(self) -> dict[str, Any]:
        """The stored assignment fields, as compared and recorded in the Audit_Log."""
        return {
            "province_id": self.province_id,
            "municipality_id": self.municipality_id,
            "settlement_area_id": self.settlement_area_id,
            "is_unlocated": self.is_unlocated,
        }


def decide_assignment(matches: Sequence[MunicipalityMatch]) -> GeographicAssignment:
    """The assignment for an Incident whose location lies inside exactly ``matches``.

    Raises ``ValueError`` if the single matched Municipality lacks the Settlement_Area node
    the point falls in; the Geographic_Hierarchy load validation (Requirement 1.9) prevents that.
    """
    distinct = {m.municipality_id: m for m in matches}
    if not distinct:
        return GeographicAssignment.unlocated(UnlocatedCause.OUTSIDE_EVERY_MUNICIPALITY)
    if len(distinct) > 1:
        return GeographicAssignment.unlocated(UnlocatedCause.MULTIPLE_MUNICIPALITIES, distinct)
    (match,) = distinct.values()
    if match.in_urban_boundary:
        area, area_id = SettlementArea.URBAN, match.urban_settlement_area_id
    else:
        area, area_id = SettlementArea.RURAL, match.rural_settlement_area_id
    if area_id is None:
        raise ValueError(f"Municipality {match.municipality_id!r} has no {area.value} Settlement_Area")
    return GeographicAssignment(
        province_id=match.province_id,
        municipality_id=match.municipality_id,
        settlement_area_id=area_id,
        settlement_area=area,
    )


@dataclass(frozen=True, slots=True)
class LocatedIncidents:
    """Containment matches per Incident, and the boundary version they were found against."""

    boundary_version: int
    matches: dict[UUID, tuple[MunicipalityMatch, ...]]

    def assignment(self, incident_id: UUID) -> GeographicAssignment:
        return decide_assignment(self.matches.get(incident_id, ()))


_BOUNDARY_VERSION = (
    "(SELECT coalesce(max(a.id), 0) FROM audit_log a WHERE a.record_type = :unit_record_type)"
)
_LOCATE = text(
    f"""
    SELECT i.id AS incident_id, {_BOUNDARY_VERSION} AS boundary_version,
           m.municipality_id, m.province_id, m.in_urban_boundary,
           m.urban_settlement_area_id, m.rural_settlement_area_id
    FROM incident i
    LEFT JOIN LATERAL (
        SELECT g.id AS municipality_id, g.parent_id AS province_id,
               coalesce(ST_Contains(g.urban_boundary, i.location), false) AS in_urban_boundary,
               (SELECT s.id FROM geographic_unit s WHERE s.parent_id = g.id AND s.settlement_area = :urban)
                   AS urban_settlement_area_id,
               (SELECT s.id FROM geographic_unit s WHERE s.parent_id = g.id AND s.settlement_area = :rural)
                   AS rural_settlement_area_id
        FROM geographic_unit g
        WHERE g.level = :municipality
          AND g.municipality_type IN (:metro, :local)
          AND ST_Contains(g.boundary, i.location)
    ) m ON true
    WHERE i.id = ANY(CAST(:ids AS uuid[]))
    ORDER BY i.id, m.municipality_id
    """
)
_VERSION = text(f"SELECT {_BOUNDARY_VERSION}")


def _params() -> dict[str, str]:
    return {
        "unit_record_type": GEOGRAPHIC_UNIT_RECORD_TYPE,
        "urban": SettlementArea.URBAN.value,
        "rural": SettlementArea.RURAL.value,
        "municipality": GeographicLevel.MUNICIPALITY.value,
        "metro": MunicipalityType.METRO.value,
        "local": MunicipalityType.LOCAL.value,
    }


def current_boundary_version(connection: Connection) -> int:
    """Id of the latest ``geographic_unit`` Audit_Log entry, or 0 before any boundary load."""
    return int(connection.execute(_VERSION, {"unit_record_type": GEOGRAPHIC_UNIT_RECORD_TYPE}).scalar_one())


def locate_incidents(connection: Connection, incident_ids: Sequence[UUID]) -> LocatedIncidents:
    """``ST_Contains`` matches for each Incident in ``incident_ids``, in one statement."""
    if not incident_ids:
        return LocatedIncidents(current_boundary_version(connection), {})
    rows = connection.execute(_LOCATE, {**_params(), "ids": [str(i) for i in incident_ids]}).all()
    matches: dict[UUID, list[MunicipalityMatch]] = {}
    version = 0
    for row in rows:
        version = int(row.boundary_version)
        found = matches.setdefault(row.incident_id, [])
        if row.municipality_id is not None:
            found.append(
                MunicipalityMatch(
                    municipality_id=row.municipality_id,
                    province_id=row.province_id,
                    in_urban_boundary=bool(row.in_urban_boundary),
                    urban_settlement_area_id=row.urban_settlement_area_id,
                    rural_settlement_area_id=row.rural_settlement_area_id,
                )
            )
    if not rows:
        version = current_boundary_version(connection)
    return LocatedIncidents(version, {k: tuple(v) for k, v in matches.items()})
