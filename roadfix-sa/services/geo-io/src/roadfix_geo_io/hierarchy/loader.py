"""Apply a boundary load to the stored Geographic_Hierarchy (Requirements 1.1-1.3, 1.9).

A boundary load carries the Municipal Demarcation Board dataset: Municipalities and their
Urban/Rural Settlement_Areas, optionally with updated national or Province nodes. The national
and Province nodes come from the seed loader (``roadfix_db.seed``) and are kept unless the load
replaces them by id. The load *is* the current dataset, so stored Municipalities and
Settlement_Areas that it omits are removed.

The resulting hierarchy (kept national/Province nodes plus the load) is validated as a whole
before anything is written. Any violation rejects the entire load with
:class:`HierarchyLoadRejected`, listing each failing Geographic_Unit id, and leaves the stored
hierarchy unchanged. An accepted load is written inside a SAVEPOINT together with a full
rebuild of ``geographic_closure``, so a database error also leaves the hierarchy unchanged.

The caller owns the transaction and commits it. Re-assigning open Incidents after a load
(Requirement 1.8) is the geographic assignment job's responsibility.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, text

from roadfix_common.db import WGS84_SRID
from roadfix_common.domain import GeographicLevel

from roadfix_geo_io.hierarchy.closure import ClosureRow, closure_rows
from roadfix_geo_io.hierarchy.models import (
    GeographicUnitRecord,
    HierarchyLoadRejected,
    HierarchyViolation,
    ViolationCode,
)
from roadfix_geo_io.hierarchy.validation import validate_hierarchy

# Deferrable self-referencing foreign keys on geographic_unit (db/migrations 0001). Deferred
# during the write so rows can be upserted in any order, then checked before the SAVEPOINT ends.
_HIERARCHY_FKS = ", ".join(
    (
        "fk_geographic_unit_parent_level",
        "fk_geographic_unit_settlement_host",
        "fk_geographic_unit_district_same_province",
    )
)

_KEPT_LEVELS = (GeographicLevel.NATIONAL.value, GeographicLevel.PROVINCE.value)

_SELECT_KEPT = text(
    "SELECT id, name, level, parent_id FROM geographic_unit WHERE level IN (:national, :province)"
)
_SELECT_IDS = text("SELECT id FROM geographic_unit")
_SELECT_REFERENCED = text(
    """
    SELECT u.id
    FROM unnest(CAST(:ids AS text[])) AS u(id)
    WHERE EXISTS (
            SELECT 1 FROM incident i
            WHERE i.province_id = u.id OR i.municipality_id = u.id OR i.settlement_area_id = u.id
        )
       OR EXISTS (SELECT 1 FROM authority a WHERE a.geographic_unit_id = u.id)
    ORDER BY u.id
    """
)
_UPSERT_UNIT = text(
    f"""
    INSERT INTO geographic_unit
        (id, name, level, parent_id, municipality_type, district_id, settlement_area,
         boundary, urban_boundary, properties)
    VALUES
        (:id, :name, :level, :parent_id, :municipality_type, :district_id, :settlement_area,
         ST_SetSRID(ST_GeomFromGeoJSON(CAST(:boundary AS text)), {WGS84_SRID}),
         ST_SetSRID(ST_GeomFromGeoJSON(CAST(:urban_boundary AS text)), {WGS84_SRID}),
         CAST(:properties AS jsonb))
    ON CONFLICT (id) DO UPDATE SET
        name = EXCLUDED.name,
        level = EXCLUDED.level,
        parent_id = EXCLUDED.parent_id,
        municipality_type = EXCLUDED.municipality_type,
        district_id = EXCLUDED.district_id,
        settlement_area = EXCLUDED.settlement_area,
        boundary = EXCLUDED.boundary,
        urban_boundary = EXCLUDED.urban_boundary,
        properties = EXCLUDED.properties,
        updated_at = now()
    """
)
_DELETE_UNITS = text("DELETE FROM geographic_unit WHERE id = ANY(CAST(:ids AS text[]))")
_INSERT_CLOSURE = text(
    "INSERT INTO geographic_closure (ancestor_id, descendant_id, depth) VALUES (:ancestor_id, :descendant_id, :depth)"
)


@dataclass(frozen=True, slots=True)
class HierarchyLoadResult:
    """Outcome of an accepted load."""

    loaded_unit_count: int
    removed_unit_ids: tuple[str, ...]
    closure_row_count: int


def load_boundaries(connection: Connection, units: Sequence[GeographicUnitRecord]) -> HierarchyLoadResult:
    """Validate and apply a boundary load; raise :class:`HierarchyLoadRejected` on any violation.

    With an ORM ``Session`` pass ``session.connection()``.
    """
    # Serialise loads and block concurrent hierarchy writes; readers are not blocked.
    connection.execute(text("LOCK TABLE geographic_unit IN SHARE ROW EXCLUSIVE MODE"))

    loaded_ids = {u.id for u in units}
    kept = [
        GeographicUnitRecord(id=row.id, name=row.name, level=row.level, parent_id=row.parent_id)
        for row in connection.execute(
            _SELECT_KEPT, {"national": _KEPT_LEVELS[0], "province": _KEPT_LEVELS[1]}
        )
        if row.id not in loaded_ids
    ]
    hierarchy = [*kept, *units]
    kept_ids = {u.id for u in kept}
    removed = sorted(
        unit_id for unit_id in connection.execute(_SELECT_IDS).scalars() if unit_id not in loaded_ids | kept_ids
    )

    violations = validate_hierarchy(hierarchy)
    violations.extend(_still_referenced(connection, removed))
    if violations:
        raise HierarchyLoadRejected(violations)

    rows = closure_rows(hierarchy)
    try:
        with connection.begin_nested():
            connection.execute(text(f"SET CONSTRAINTS {_HIERARCHY_FKS} DEFERRED"))
            connection.execute(text("DELETE FROM geographic_closure"))
            if removed:
                connection.execute(_DELETE_UNITS, {"ids": removed})
            if units:
                connection.execute(_UPSERT_UNIT, [_unit_params(u) for u in units])
            # Check the deferred foreign keys now, inside the SAVEPOINT.
            connection.execute(text(f"SET CONSTRAINTS {_HIERARCHY_FKS} IMMEDIATE"))
            connection.execute(_INSERT_CLOSURE, [_closure_params(r) for r in rows])
    finally:
        # Do not leave the caller's transaction with deferred hierarchy checks.
        connection.execute(text(f"SET CONSTRAINTS {_HIERARCHY_FKS} IMMEDIATE"))

    return HierarchyLoadResult(
        loaded_unit_count=len(units),
        removed_unit_ids=tuple(removed),
        closure_row_count=len(rows),
    )


def _still_referenced(connection: Connection, removed: list[str]) -> list[HierarchyViolation]:
    """Units the load would remove that Incidents or Authorities still point at."""
    if not removed:
        return []
    return [
        HierarchyViolation(
            unit_id=unit_id,
            code=ViolationCode.STILL_REFERENCED,
            message="the load omits this Geographic_Unit, but Incidents or Authorities still reference it",
        )
        for unit_id in connection.execute(_SELECT_REFERENCED, {"ids": removed}).scalars()
    ]


def _geojson(geometry: dict[str, Any] | None) -> str | None:
    return None if geometry is None else json.dumps(geometry)


def _unit_params(unit: GeographicUnitRecord) -> dict[str, Any]:
    return {
        "id": unit.id,
        "name": unit.name,
        "level": unit.level.value,
        "parent_id": unit.parent_id,
        "municipality_type": None if unit.municipality_type is None else unit.municipality_type.value,
        "district_id": unit.district_id,
        "settlement_area": None if unit.settlement_area is None else unit.settlement_area.value,
        "boundary": _geojson(unit.boundary),
        "urban_boundary": _geojson(unit.urban_boundary),
        "properties": json.dumps(unit.properties),
    }


def _closure_params(row: ClosureRow) -> dict[str, Any]:
    return {"ancestor_id": row.ancestor_id, "descendant_id": row.descendant_id, "depth": row.depth}
