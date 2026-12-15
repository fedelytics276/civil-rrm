"""Value objects for Geographic_Hierarchy loads (Requirement 1).

A :class:`GeographicUnitRecord` is one node as delivered by a boundary load (the Geo_Parser
produces these from GeoJSON). Cross-record rules are deliberately *not* checked on the model:
the load validator checks the whole set at once so a rejected load can list every failing
Geographic_Unit identifier (Requirement 1.9).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field

from roadfix_common.domain import DomainModel, GeographicLevel, MunicipalityType, SettlementArea


class GeographicUnitRecord(DomainModel):
    """One Geographic_Unit node.

    ``boundary`` and ``urban_boundary`` are GeoJSON geometry objects in WGS84 (Polygon or
    MultiPolygon). ``district_id`` is set only on Local Municipalities; ``settlement_area``
    only on Settlement_Area nodes; ``municipality_type`` only on Municipalities.
    """

    id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    level: GeographicLevel
    parent_id: str | None = None
    municipality_type: MunicipalityType | None = None
    district_id: str | None = None
    settlement_area: SettlementArea | None = None
    boundary: dict[str, Any] | None = None
    urban_boundary: dict[str, Any] | None = None
    properties: dict[str, Any] = Field(default_factory=dict)


class ViolationCode(StrEnum):
    """Why a Geographic_Unit (or the load as a whole) breaks the hierarchy rules."""

    DUPLICATE_ID = "duplicate_id"
    NATIONAL_COUNT = "national_count"
    PROVINCE_COUNT = "province_count"
    INVALID_ATTRIBUTES = "invalid_attributes"
    MISSING_PARENT = "missing_parent"
    WRONG_PARENT_LEVEL = "wrong_parent_level"
    MISSING_DISTRICT = "missing_district"
    INVALID_DISTRICT = "invalid_district"
    SETTLEMENT_AREAS = "settlement_areas"
    STILL_REFERENCED = "still_referenced"


class HierarchyViolation(DomainModel):
    """One broken rule. ``unit_id`` is ``None`` only when no single unit is at fault
    (a load with no national node)."""

    unit_id: str | None
    code: ViolationCode
    message: str


class HierarchyLoadRejected(Exception):
    """The whole boundary load was rejected; the stored hierarchy is unchanged (Requirement 1.9)."""

    def __init__(self, violations: list[HierarchyViolation]) -> None:
        if not violations:
            raise ValueError("a rejected load needs at least one violation")
        self.violations = list(violations)
        ids = self.failing_unit_ids
        listed = ", ".join(ids) if ids else "(no single unit)"
        super().__init__(
            f"Geographic_Hierarchy load rejected with {len(self.violations)} violation(s); "
            f"failing Geographic_Unit ids: {listed}"
        )

    @property
    def failing_unit_ids(self) -> list[str]:
        """Each failing Geographic_Unit id once, in the order first reported."""
        return list(dict.fromkeys(v.unit_id for v in self.violations if v.unit_id is not None))
