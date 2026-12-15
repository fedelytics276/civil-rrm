"""Apply a GeoJSON import to the Road_Ownership_Map and Geographic_Hierarchy (Requirements 6.1, 7.5, 7.8, 7.9).

One import is one database transaction (:func:`~roadfix_common.audit.audited_transaction`):

1. The file is parsed against the registered Authorities and existing Geographic_Units
   (:func:`~roadfix_geo_io.geojson.parse_geojson`).
2. Road_Segments are upserted (:func:`apply_road_segments`). Segments the file does not
   name are left as they are. The single-owner invariant is checked before and after the
   write (:mod:`roadfix_geo_io.ownership`).
3. If the file holds boundaries, they are applied as a boundary load
   (:func:`apply_boundaries`, which calls :func:`~roadfix_geo_io.hierarchy.load_boundaries`:
   the load is the current Municipal Demarcation Board dataset, so stored Municipalities and
   Settlement_Areas it omits are removed). A file with no boundaries leaves the hierarchy alone.
4. One Audit_Log entry is written per added or changed Road_Segment (identifier, previous and
   new owning Authority; actor and timestamp are on the entry), per added, changed or removed
   Geographic_Unit, and one summary entry for the import with its counts.

Any rejection (:class:`~roadfix_geo_io.geojson.GeoImportRejected`,
:class:`~roadfix_geo_io.ownership.OwnershipChangeRejected`,
:class:`~roadfix_geo_io.hierarchy.HierarchyLoadRejected`), database error or Audit_Log write
failure rolls the whole transaction back, so every Road_Segment, boundary and
Road_Ownership_Map entry is unchanged (Requirement 7.5).

A record is *unchanged* when every stored field equals the file's value, with coordinates
equal to within 0.0000001 degrees (the Requirement 7.7 equivalence); unchanged records are not
rewritten.

After a commit that added, changed or removed any Geographic_Unit, the service calls its
``on_boundaries_loaded`` hook with a :class:`BoundariesLoaded` event. The Incident geographic
assignment job registers here to re-assign open Incidents within 24 hours (Requirement 1.8).
The hook runs after the commit: a failing hook is logged and does not undo the import.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditedTransaction, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef
from roadfix_common.db import WGS84_SRID
from roadfix_common.domain import DomainModel, GeographicLevel
from roadfix_geo_io.geojson import (
    ExportKind,
    ExportScope,
    RoadSegmentRecord,
    dump_geojson,
    parse_geojson,
    select_boundaries,
    select_road_segments,
)
from roadfix_geo_io.hierarchy import GeographicUnitRecord, load_boundaries
from roadfix_geo_io.ownership import OwnershipChangeRejected, check_single_owner, verify_stored_owners

logger = logging.getLogger(__name__)

GEO_RECORD_TYPE = "geo_exchange"
"""``record_type`` for access checks on the import and export endpoints."""
IMPORT_RECORD_TYPE = "geo_import"
ROAD_SEGMENT_RECORD_TYPE = "road_segment"
GEOGRAPHIC_UNIT_RECORD_TYPE = "geographic_unit"
COORDINATE_TOLERANCE = 1e-7

_SEGMENT_FIELDS = ("owner_authority_id", "geometry", "properties")
_UNIT_FIELDS = (
    "name",
    "level",
    "parent_id",
    "municipality_type",
    "district_id",
    "settlement_area",
    "boundary",
    "urban_boundary",
    "properties",
)
_GEOMETRY_FIELDS = frozenset({"geometry", "boundary", "urban_boundary"})


# --- Results ------------------------------------------------------------------------------------


class RecordCounts(DomainModel):
    """Records added, changed and unchanged by an import (Requirement 7.9)."""

    added: int = 0
    changed: int = 0
    unchanged: int = 0


@dataclass(frozen=True, slots=True)
class SegmentChange:
    """An added (``previous_owner`` ``None``) or changed Road_Segment."""

    road_segment_id: str
    previous_owner: str | None
    new_owner: str
    changed_fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RoadSegmentApplyResult:
    counts: RecordCounts = field(default_factory=RecordCounts)
    changes: tuple[SegmentChange, ...] = ()


@dataclass(frozen=True, slots=True)
class UnitChange:
    """An added (``previous`` ``None``), changed or removed (``new`` ``None``) Geographic_Unit.

    ``previous`` and ``new`` hold the non-geometry fields that differ; changed geometry fields
    are only named in ``changed_fields``.
    """

    unit_id: str
    action: AuditActionType
    changed_fields: tuple[str, ...]
    previous: dict[str, Any] | None
    new: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class BoundaryApplyResult:
    counts: RecordCounts = field(default_factory=RecordCounts)
    changes: tuple[UnitChange, ...] = ()

    def unit_ids(self, action: AuditActionType) -> tuple[str, ...]:
        return tuple(c.unit_id for c in self.changes if c.action is action)


class GeoImportResult(DomainModel):
    """What an applied import did, as shown to the Platform_Administrator (Requirement 7.9)."""

    import_id: UUID
    applied_at: datetime
    applied_by: str
    road_segments: RecordCounts
    boundaries: RecordCounts
    removed_geographic_unit_ids: tuple[str, ...] = Field(
        default=(), description="Municipalities and Settlement_Areas the boundary load removed"
    )


@dataclass(frozen=True, slots=True)
class BoundariesLoaded:
    """Event for the ``on_boundaries_loaded`` hook, sent after a committed boundary change."""

    import_id: UUID
    applied_at: datetime
    applied_by: str
    added_unit_ids: tuple[str, ...]
    changed_unit_ids: tuple[str, ...]
    removed_unit_ids: tuple[str, ...]


BoundariesLoadedHook = Callable[[BoundariesLoaded], None]


# --- Comparison ---------------------------------------------------------------------------------


def _same_coordinates(a: Any, b: Any, tolerance: float) -> bool:
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same_coordinates(x, y, tolerance) for x, y in zip(a, b, strict=True))
    numbers = (int, float)
    if isinstance(a, numbers) and isinstance(b, numbers) and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(a - b) <= tolerance
    return False


def same_geometry(a: dict[str, Any] | None, b: dict[str, Any] | None, tolerance: float = COORDINATE_TOLERANCE) -> bool:
    """GeoJSON geometries of the same type whose coordinates agree to within ``tolerance``."""
    if a is None or b is None:
        return a is None and b is None
    return a.get("type") == b.get("type") and _same_coordinates(a.get("coordinates"), b.get("coordinates"), tolerance)


def _changed_fields(before: DomainModel, after: DomainModel, names: Sequence[str]) -> tuple[str, ...]:
    changed = []
    for name in names:
        old, new = getattr(before, name), getattr(after, name)
        same = same_geometry(old, new) if name in _GEOMETRY_FIELDS else old == new
        if not same:
            changed.append(name)
    return tuple(changed)


def _json(value: str | None) -> dict[str, Any] | None:
    return None if value is None else json.loads(value)


def _require_unique(ids: Sequence[str], what: str) -> None:
    if len(set(ids)) != len(ids):
        raise ValueError(f"{what} ids must be unique within one import")


# --- Road_Ownership_Map -------------------------------------------------------------------------

_SELECT_SEGMENTS = text(
    """
    SELECT id, owner_authority_id, ST_AsGeoJSON(geometry, 15) AS geometry, properties
    FROM road_segment WHERE id = ANY(CAST(:ids AS text[]))
    """
)
_UPSERT_SEGMENT = text(
    f"""
    INSERT INTO road_segment (id, owner_authority_id, geometry, properties)
    VALUES (:id, :owner_authority_id, ST_SetSRID(ST_GeomFromGeoJSON(CAST(:geometry AS text)), {WGS84_SRID}),
            CAST(:properties AS jsonb))
    ON CONFLICT (id) DO UPDATE SET
        owner_authority_id = EXCLUDED.owner_authority_id,
        geometry = EXCLUDED.geometry,
        properties = EXCLUDED.properties,
        updated_at = now()
    """
)


def apply_road_segments(
    connection: Connection,
    segments: Sequence[RoadSegmentRecord],
    authority_ids: Collection[str],
) -> RoadSegmentApplyResult:
    """Upsert ``segments`` into the Road_Ownership_Map; the caller owns the transaction.

    Raises :class:`OwnershipChangeRejected` if any segment would not have exactly one
    registered owner; the write happens in a SAVEPOINT that is rolled back in that case.
    """
    _require_unique([s.id for s in segments], "Road_Segment")
    violations = check_single_owner(((s.id, s.owner_authority_id) for s in segments), authority_ids)
    if violations:
        raise OwnershipChangeRejected(violations)
    if not segments:
        return RoadSegmentApplyResult()

    # Serialise Road_Ownership_Map writers so previous owners read here stay current.
    connection.execute(text("LOCK TABLE road_segment IN SHARE ROW EXCLUSIVE MODE"))
    stored = {
        row.id: RoadSegmentRecord(
            id=row.id, owner_authority_id=row.owner_authority_id, geometry=_json(row.geometry), properties=row.properties
        )
        for row in connection.execute(_SELECT_SEGMENTS, {"ids": [s.id for s in segments]})
    }
    changes: list[SegmentChange] = []
    writes: list[RoadSegmentRecord] = []
    for segment in segments:
        before = stored.get(segment.id)
        if before is None:
            changes.append(SegmentChange(segment.id, None, segment.owner_authority_id, _SEGMENT_FIELDS))
        elif fields := _changed_fields(before, segment, _SEGMENT_FIELDS):
            changes.append(SegmentChange(segment.id, before.owner_authority_id, segment.owner_authority_id, fields))
        else:
            continue
        writes.append(segment)

    if writes:
        with connection.begin_nested():
            connection.execute(
                _UPSERT_SEGMENT,
                [
                    {
                        "id": s.id,
                        "owner_authority_id": s.owner_authority_id,
                        "geometry": json.dumps(s.geometry),
                        "properties": json.dumps(s.properties),
                    }
                    for s in writes
                ],
            )
            violations = verify_stored_owners(connection, {s.id: s.owner_authority_id for s in writes})
            if violations:
                raise OwnershipChangeRejected(violations)

    added = sum(1 for c in changes if c.previous_owner is None)
    counts = RecordCounts(added=added, changed=len(changes) - added, unchanged=len(segments) - len(changes))
    return RoadSegmentApplyResult(counts=counts, changes=tuple(changes))


# --- Geographic_Unit boundaries -----------------------------------------------------------------

_SELECT_UNITS = text(
    """
    SELECT id, name, level, parent_id, municipality_type, district_id, settlement_area,
           ST_AsGeoJSON(boundary, 15) AS boundary, ST_AsGeoJSON(urban_boundary, 15) AS urban_boundary,
           properties
    FROM geographic_unit WHERE id = ANY(CAST(:ids AS text[]))
    """
)
# Units a load can remove: everything below the national and Province nodes (see load_boundaries).
_SELECT_REMOVABLE = text(
    "SELECT id, name, level, parent_id FROM geographic_unit WHERE level NOT IN (:national, :province)"
)


def _scalar_values(unit: GeographicUnitRecord, names: Collection[str]) -> dict[str, Any]:
    dumped = unit.model_dump(mode="json")
    return {n: dumped[n] for n in names if n not in _GEOMETRY_FIELDS}


def apply_boundaries(connection: Connection, units: Sequence[GeographicUnitRecord]) -> BoundaryApplyResult:
    """Apply ``units`` as a boundary load; raises :class:`HierarchyLoadRejected` on any violation.

    The caller owns the transaction and must not call this for a file without boundaries: an
    empty load would remove every Municipality.
    """
    if not units:
        raise ValueError("a boundary load needs at least one Geographic_Unit")
    _require_unique([u.id for u in units], "Geographic_Unit")
    # Same lock load_boundaries takes; taken first so the comparison reads what the load replaces.
    connection.execute(text("LOCK TABLE geographic_unit IN SHARE ROW EXCLUSIVE MODE"))
    stored = {
        row.id: GeographicUnitRecord(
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
        for row in connection.execute(_SELECT_UNITS, {"ids": [u.id for u in units]})
    }
    removable = {
        row.id: {"name": row.name, "level": row.level, "parent_id": row.parent_id}
        for row in connection.execute(
            _SELECT_REMOVABLE,
            {"national": GeographicLevel.NATIONAL.value, "province": GeographicLevel.PROVINCE.value},
        )
    }

    load = load_boundaries(connection, units)

    changes: list[UnitChange] = []
    unchanged = 0
    for unit in units:
        before = stored.get(unit.id)
        if before is None:
            changes.append(
                UnitChange(unit.id, AuditActionType.CREATE, _UNIT_FIELDS, None, _scalar_values(unit, _UNIT_FIELDS))
            )
        elif fields := _changed_fields(before, unit, _UNIT_FIELDS):
            changes.append(
                UnitChange(
                    unit.id,
                    AuditActionType.CHANGE,
                    fields,
                    _scalar_values(before, fields),
                    _scalar_values(unit, fields),
                )
            )
        else:
            unchanged += 1
    changes.extend(
        UnitChange(unit_id, AuditActionType.DELETE, (), removable.get(unit_id, {}), None)
        for unit_id in load.removed_unit_ids
    )
    added = sum(1 for c in changes if c.action is AuditActionType.CREATE)
    changed = sum(1 for c in changes if c.action is AuditActionType.CHANGE)
    return BoundaryApplyResult(
        counts=RecordCounts(added=added, changed=changed, unchanged=unchanged), changes=tuple(changes)
    )


# --- Service ------------------------------------------------------------------------------------


class GeoExchangeService:
    """``POST /geo/import`` and ``GET /geo/export`` behind the Platform_Administrator permission."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        on_boundaries_loaded: BoundariesLoadedHook | None = None,
    ) -> None:
        self._factory = factory
        self._access = access
        self._on_boundaries_loaded = on_boundaries_loaded

    def authorize(self, principal: Principal, action: str) -> None:
        """Require ``road_ownership_map:manage``; a denial is audited and raises ``AccessDenied``."""
        self._access.require(principal, Permission.ROAD_OWNERSHIP_MAP_MANAGE, ResourceRef(GEO_RECORD_TYPE, action))

    def import_geojson(self, principal: Principal, content: bytes | str) -> GeoImportResult:
        """Parse and apply a whole GeoJSON file, or reject it and change nothing.

        Raises :class:`~roadfix_geo_io.geojson.GeoImportRejected`,
        :class:`OwnershipChangeRejected`, :class:`~roadfix_geo_io.hierarchy.HierarchyLoadRejected`,
        ``AccessDenied`` or :class:`~roadfix_common.audit.AuditWriteError`.
        """
        self.authorize(principal, "import")
        import_id = uuid4()
        with audited_transaction(self._factory, self._access.audit) as tx:
            connection = tx.session.connection()
            authority_ids = set(connection.execute(text("SELECT id FROM authority")).scalars())
            unit_ids = set(connection.execute(text("SELECT id FROM geographic_unit")).scalars())
            parsed = parse_geojson(content, authority_ids=authority_ids, geographic_unit_ids=unit_ids)
            segments = apply_road_segments(connection, parsed.road_segments, authority_ids)
            boundaries = apply_boundaries(connection, parsed.boundaries) if parsed.boundaries else BoundaryApplyResult()
            result = GeoImportResult(
                import_id=import_id,
                applied_at=self._access.audit.clock.now_to_second(),
                applied_by=principal.subject,
                road_segments=segments.counts,
                boundaries=boundaries.counts,
                removed_geographic_unit_ids=boundaries.unit_ids(AuditActionType.DELETE),
            )
            self._audit(tx, result, segments, boundaries)

        if boundaries.changes:
            self._notify_boundaries_loaded(result, boundaries)
        return result

    def export_geojson(self, principal: Principal, kind: ExportKind, scope: ExportScope) -> bytes:
        """The GeoJSON file for ``kind`` records in ``scope``; raises ``ExportScopeNotFound``."""
        self.authorize(principal, "export")
        with self._factory() as session, session.begin():
            connection = session.connection()
            if kind is ExportKind.ROAD_SEGMENTS:
                return dump_geojson(road_segments=select_road_segments(connection, scope))
            return dump_geojson(boundaries=select_boundaries(connection, scope))

    def _audit(
        self,
        tx: AuditedTransaction,
        result: GeoImportResult,
        segments: RoadSegmentApplyResult,
        boundaries: BoundaryApplyResult,
    ) -> None:
        actor, import_id = result.applied_by, str(result.import_id)
        for change in segments.changes:
            added = change.previous_owner is None
            tx.record(
                AuditRecord(
                    actor=actor,
                    action_type=AuditActionType.CREATE if added else AuditActionType.CHANGE,
                    record_type=ROAD_SEGMENT_RECORD_TYPE,
                    record_id=change.road_segment_id,
                    previous_value=None if added else {"owner_authority_id": change.previous_owner},
                    new_value={
                        "owner_authority_id": change.new_owner,
                        "changed_fields": list(change.changed_fields),
                        "import_id": import_id,
                    },
                )
            )
        for unit in boundaries.changes:
            tx.record(
                AuditRecord(
                    actor=actor,
                    action_type=unit.action,
                    record_type=GEOGRAPHIC_UNIT_RECORD_TYPE,
                    record_id=unit.unit_id,
                    previous_value=unit.previous,
                    new_value=None
                    if unit.new is None
                    else {**unit.new, "changed_fields": list(unit.changed_fields), "import_id": import_id},
                )
            )
        tx.record(
            AuditRecord(
                actor=actor,
                action_type=AuditActionType.CREATE,
                record_type=IMPORT_RECORD_TYPE,
                record_id=import_id,
                new_value=result.model_dump(mode="json", exclude={"import_id", "applied_by", "applied_at"}),
            )
        )

    def _notify_boundaries_loaded(self, result: GeoImportResult, boundaries: BoundaryApplyResult) -> None:
        if self._on_boundaries_loaded is None:
            return
        event = BoundariesLoaded(
            import_id=result.import_id,
            applied_at=result.applied_at,
            applied_by=result.applied_by,
            added_unit_ids=boundaries.unit_ids(AuditActionType.CREATE),
            changed_unit_ids=boundaries.unit_ids(AuditActionType.CHANGE),
            removed_unit_ids=boundaries.unit_ids(AuditActionType.DELETE),
        )
        try:
            self._on_boundaries_loaded(event)
        except Exception:
            # The import is committed and must be confirmed; the hook owner retries or catches up.
            logger.exception("on_boundaries_loaded hook failed for import %s", result.import_id)
