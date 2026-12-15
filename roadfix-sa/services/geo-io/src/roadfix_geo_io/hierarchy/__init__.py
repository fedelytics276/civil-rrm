"""Geographic_Hierarchy model, whole-load validation and closure-table maintenance (Requirement 1)."""

from roadfix_geo_io.hierarchy.closure import ClosureRow, closure_rows
from roadfix_geo_io.hierarchy.loader import HierarchyLoadResult, load_boundaries
from roadfix_geo_io.hierarchy.models import (
    GeographicUnitRecord,
    HierarchyLoadRejected,
    HierarchyViolation,
    ViolationCode,
)
from roadfix_geo_io.hierarchy.validation import PROVINCE_COUNT, validate_hierarchy

__all__ = [
    "PROVINCE_COUNT",
    "ClosureRow",
    "GeographicUnitRecord",
    "HierarchyLoadRejected",
    "HierarchyLoadResult",
    "HierarchyViolation",
    "ViolationCode",
    "closure_rows",
    "load_boundaries",
    "validate_hierarchy",
]
