"""Select the records for a GeoJSON export and print them (Requirement 7.6).

An export covers Road_Segments or Geographic_Unit boundaries for one scope:

* the nation: every Road_Segment, or every Geographic_Unit that has a boundary;
* a Geographic_Unit: the boundaries of that unit and its descendants (closure table, which
  includes a District's Local Municipalities), or the Road_Segments that intersect any of
  those boundaries;
* an Authority: the Road_Segments it owns, or the boundaries of its jurisdiction unit and
  its descendants (none when the Authority has no jurisdiction unit).

Records are ordered by id so repeated exports are identical. Geometries are read with 15
decimal digits, well inside the 0.0000001 degree round-trip tolerance (Requirement 7.7).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import Connection, text

from roadfix_geo_io.geojson.models import RoadSegmentRecord
from roadfix_geo_io.geojson.printer import print_geojson
from roadfix_geo_io.hierarchy.models import GeographicUnitRecord


class ExportKind(StrEnum):
    ROAD_SEGMENTS = "road_segments"
    BOUNDARIES = "boundaries"


class ExportScopeNotFound(LookupError):
    """The selected Geographic_Unit or Authority does not exist."""


@dataclass(frozen=True, slots=True)
class ExportScope:
    """The nation (both ids ``None``), one Geographic_Unit or one Authority."""

    geographic_unit_id: str | None = None
    authority_id: str | None = None

    def __post_init__(self) -> None:
        if self.geographic_unit_id is not None and self.authority_id is not None:
            raise ValueError("an export scope is the nation, one Geographic_Unit or one Authority, not both")

    @classmethod
    def nation(cls) -> ExportScope:
        return cls()

    @classmethod
    def geographic_unit(cls, unit_id: str) -> ExportScope:
        return cls(geographic_unit_id=unit_id)

    @classmethod
    def authority(cls, authority_id: str) -> ExportScope:
        return cls(authority_id=authority_id)


_SEGMENTS = """
    SELECT r.id, r.owner_authority_id, ST_AsGeoJSON(r.geometry, 15) AS geometry, r.properties
    FROM road_segment r
"""
_SEGMENTS_BY_SCOPE = {
    "nation": text(_SEGMENTS + " ORDER BY r.id"),
    "authority": text(_SEGMENTS + " WHERE r.owner_authority_id = :scope_id ORDER BY r.id"),
    "unit": text(
        _SEGMENTS
        + """
    WHERE EXISTS (
        SELECT 1
        FROM geographic_closure c
        JOIN geographic_unit g ON g.id = c.descendant_id
        WHERE c.ancestor_id = :scope_id AND g.boundary IS NOT NULL AND ST_Intersects(g.boundary, r.geometry)
    )
    ORDER BY r.id
    """
    ),
}
_UNITS = """
    SELECT g.id, g.name, g.level, g.parent_id, g.municipality_type, g.district_id, g.settlement_area,
           ST_AsGeoJSON(g.boundary, 15) AS boundary, ST_AsGeoJSON(g.urban_boundary, 15) AS urban_boundary,
           g.properties
    FROM geographic_unit g
"""
_IN_SUBTREE = " JOIN geographic_closure c ON c.descendant_id = g.id WHERE c.ancestor_id = {ancestor} AND"
_UNITS_BY_SCOPE = {
    "nation": text(_UNITS + " WHERE g.boundary IS NOT NULL ORDER BY g.id"),
    "unit": text(_UNITS + _IN_SUBTREE.format(ancestor=":scope_id") + " g.boundary IS NOT NULL ORDER BY g.id"),
    "authority": text(
        _UNITS
        + _IN_SUBTREE.format(ancestor="(SELECT a.geographic_unit_id FROM authority a WHERE a.id = :scope_id)")
        + " g.boundary IS NOT NULL ORDER BY g.id"
    ),
}
_UNIT_EXISTS = text("SELECT EXISTS (SELECT 1 FROM geographic_unit WHERE id = :scope_id)")
_AUTHORITY_EXISTS = text("SELECT EXISTS (SELECT 1 FROM authority WHERE id = :scope_id)")


def _resolve(connection: Connection, scope: ExportScope) -> tuple[str, dict[str, Any]]:
    """The query key and parameters for ``scope``; raises :class:`ExportScopeNotFound`."""
    if scope.geographic_unit_id is not None:
        key, scope_id, exists, what = "unit", scope.geographic_unit_id, _UNIT_EXISTS, "Geographic_Unit"
    elif scope.authority_id is not None:
        key, scope_id, exists, what = "authority", scope.authority_id, _AUTHORITY_EXISTS, "Authority"
    else:
        return "nation", {}
    if not connection.execute(exists, {"scope_id": scope_id}).scalar_one():
        raise ExportScopeNotFound(f"{what} {scope_id!r} does not exist")
    return key, {"scope_id": scope_id}


def _json(value: str | None) -> dict[str, Any] | None:
    return None if value is None else json.loads(value)


def select_road_segments(connection: Connection, scope: ExportScope) -> list[RoadSegmentRecord]:
    key, params = _resolve(connection, scope)
    return [
        RoadSegmentRecord(
            id=row.id,
            owner_authority_id=row.owner_authority_id,
            geometry=_json(row.geometry),
            properties=row.properties,
        )
        for row in connection.execute(_SEGMENTS_BY_SCOPE[key], params)
    ]


def select_boundaries(connection: Connection, scope: ExportScope) -> list[GeographicUnitRecord]:
    key, params = _resolve(connection, scope)
    return [
        GeographicUnitRecord(
            id=row.id,
            name=row.name,
            level=row.level,
            parent_id=row.parent_id,
            municipality_type=row.municipality_type,
            district_id=row.district_id,
            settlement_area=row.settlement_area,
            boundary=_json(row.boundary),
            urban_boundary=_json(row.urban_boundary),
            properties=row.properties,
        )
        for row in connection.execute(_UNITS_BY_SCOPE[key], params)
    ]


def export_geojson(connection: Connection, kind: ExportKind, scope: ExportScope) -> dict[str, Any]:
    """The GeoJSON FeatureCollection for ``kind`` records in ``scope``."""
    if kind is ExportKind.ROAD_SEGMENTS:
        return print_geojson(road_segments=select_road_segments(connection, scope))
    return print_geojson(boundaries=select_boundaries(connection, scope))
