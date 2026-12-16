"""Paved road length per Settlement_Area, for the backlog density map (Requirement 3.11).

Assumption 4 of the requirements takes the paved road length from the Road_Ownership_Map. A
Road_Segment counts as paved when its GeoJSON ``properties`` (kept by the import, 7.7) carry
``surface`` with one of :data:`PAVED_SURFACES` (any case) or ``paved`` true; a segment with
neither is not counted. Each segment is measured, on the WGS84 spheroid, only for the part
inside the Settlement_Area: Urban is the Municipality boundary inside its urban boundary, Rural
the rest of the boundary (all of it when there is no urban boundary), as in the Incident
assignment of Requirement 1.4.

:func:`refresh_road_lengths` replaces ``dashboard_road_length`` (revision ``0018``) in one
transaction. A Settlement_Area whose Municipality has no boundary gets no row: its length is
unknown. The dashboard aggregation worker runs it daily (``tasks``); the metrics API sums the
rows of a unit's Settlement_Areas through ``geographic_closure``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from roadfix_common.domain import GeographicLevel, SettlementArea
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

PAVED_SURFACES: tuple[str, ...] = ("paved", "sealed", "surfaced", "asphalt", "bitumen", "tar", "concrete")
"""``surface`` values (lower case) of a paved Road_Segment."""
SURFACE_PROPERTY = "surface"
PAVED_PROPERTY = "paved"


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_SURFACES = ", ".join(_literal(s) for s in PAVED_SURFACES)
PAVED_CONDITION = (
    f"(lower(btrim(r.properties ->> {_literal(SURFACE_PROPERTY)})) IN ({_SURFACES})"
    f" OR lower(btrim(r.properties ->> {_literal(PAVED_PROPERTY)})) IN ('true', 'yes', '1'))"
)
"""Road_Segment ``r`` is paved."""

_URBAN = _literal(SettlementArea.URBAN.value)
_LEVEL = _literal(GeographicLevel.SETTLEMENT_AREA.value)

_DELETE = text("DELETE FROM dashboard_road_length")
_INSERT = text(
    f"""
    WITH area AS (
        SELECT sa.id AS settlement_area_id,
               CASE WHEN sa.settlement_area = {_URBAN}
                    THEN CASE WHEN m.urban_boundary IS NOT NULL THEN ST_Intersection(m.boundary, m.urban_boundary) END
                    ELSE CASE WHEN m.urban_boundary IS NOT NULL THEN ST_Difference(m.boundary, m.urban_boundary)
                              ELSE m.boundary END
               END AS geom
        FROM geographic_unit sa JOIN geographic_unit m ON m.id = sa.parent_id
        WHERE sa.level = {_LEVEL} AND m.boundary IS NOT NULL
    )
    INSERT INTO dashboard_road_length (settlement_area_id, paved_km, segment_count, computed_at)
    SELECT a.settlement_area_id,
           round(CAST(COALESCE(sum(ST_Length(CAST(
               -- A segment wholly inside the area is taken as is: cheaper, and some GEOS
               -- releases (3.9.0) return an empty intersection for such a segment.
               CASE WHEN ST_CoveredBy(r.geometry, a.geom) THEN r.geometry
                    ELSE ST_CollectionExtract(ST_Intersection(r.geometry, a.geom), 2) END AS geography))), 0)
               AS numeric) / 1000, 3),
           count(r.id), :now
    FROM area a
    LEFT JOIN road_segment r
      ON a.geom IS NOT NULL AND NOT ST_IsEmpty(a.geom) AND ST_Intersects(r.geometry, a.geom) AND {PAVED_CONDITION}
    GROUP BY a.settlement_area_id
    """
)


@dataclass(frozen=True, slots=True)
class RoadLengthRefreshResult:
    settlement_areas: int
    """Settlement_Areas with a known paved road length."""


def refresh_road_lengths(factory: sessionmaker[Session], now: datetime) -> RoadLengthRefreshResult:
    """Re-measure the paved road length of every Settlement_Area."""
    with factory() as session, session.begin():
        session.execute(_DELETE)
        inserted = session.execute(_INSERT, {"now": now}).rowcount
    return RoadLengthRefreshResult(settlement_areas=inserted)


__all__ = ["PAVED_CONDITION", "PAVED_SURFACES", "RoadLengthRefreshResult", "refresh_road_lengths"]
