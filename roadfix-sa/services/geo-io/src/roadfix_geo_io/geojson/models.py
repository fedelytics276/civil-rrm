"""Records, limits and rejection errors for GeoJSON exchange (Requirement 7).

The Geo_Parser turns LineString/MultiLineString features into :class:`RoadSegmentRecord`
values and Polygon/MultiPolygon features into
:class:`~roadfix_geo_io.hierarchy.GeographicUnitRecord` boundary values. A file is accepted or
rejected as a whole: every rejection is a :class:`GeoImportRejected`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field

from roadfix_common.domain import DomainModel

# Requirement 7.4. "MB" is read as MiB, the usual meaning for an upload limit.
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_FEATURES = 500_000
# Requirement 7.2: the error lists at most this many failing features, plus the total count.
MAX_LISTED_FAILURES = 1_000


class RoadSegmentRecord(DomainModel):
    """One Road_Segment of the Road_Ownership_Map.

    ``geometry`` is a GeoJSON LineString or MultiLineString in WGS84. ``properties`` holds the
    feature's other properties so they survive a parse-print-parse round-trip (Requirement 7.7).
    """

    id: str = Field(min_length=1, max_length=100)
    owner_authority_id: str = Field(min_length=1, max_length=100)
    geometry: dict[str, Any]
    properties: dict[str, Any] = Field(default_factory=dict)


class GeoFailureCode(StrEnum):
    """Why a feature fails validation (Requirements 7.2, 7.3)."""

    INVALID_FEATURE = "invalid_feature"
    UNSUPPORTED_GEOMETRY = "unsupported_geometry"
    INVALID_GEOMETRY = "invalid_geometry"
    COORDINATE_OUT_OF_RANGE = "coordinate_out_of_range"
    MISSING_PROPERTY = "missing_property"
    INVALID_PROPERTY = "invalid_property"
    UNKNOWN_AUTHORITY = "unknown_authority"
    UNKNOWN_PARENT = "unknown_parent"
    DUPLICATE_ID = "duplicate_id"


class FeatureProblem(DomainModel):
    code: GeoFailureCode
    message: str


class FeatureFailure(DomainModel):
    """Every problem found on one feature. ``index`` is the zero-based position in
    ``features``; ``feature_id`` is ``None`` when the feature has no usable identifier."""

    index: int
    feature_id: str | None
    problems: tuple[FeatureProblem, ...]


class GeoLimit(StrEnum):
    FILE_SIZE = "file_size"
    FEATURE_COUNT = "feature_count"


class GeoImportRejected(Exception):
    """The Geo_Parser rejected the whole file; nothing from it may be applied (Requirement 7.5)."""


class GeoLimitExceeded(GeoImportRejected):
    """The file is over the size or feature-count limit and was not parsed (Requirement 7.4)."""

    def __init__(self, limit: GeoLimit, maximum: int, actual: int) -> None:
        self.limit = limit
        self.maximum = maximum
        self.actual = actual
        if limit is GeoLimit.FILE_SIZE:
            message = f"GeoJSON file is {actual} bytes; the limit is {maximum} bytes (200 MB)"
        else:
            message = f"GeoJSON file has {actual} features; the limit is {maximum} features"
        super().__init__(message)


class GeoFileInvalid(GeoImportRejected):
    """The file as a whole is not an RFC 7946 WGS84 FeatureCollection (Requirement 7.2)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"GeoJSON file rejected: {reason}")


class GeoFeaturesRejected(GeoImportRejected):
    """One or more features failed validation (Requirements 7.2, 7.3).

    ``failures`` lists the first :data:`MAX_LISTED_FAILURES` failing features in file order;
    ``total_failing_features`` counts all of them.
    """

    def __init__(self, failures: list[FeatureFailure], total_failing_features: int) -> None:
        if not failures or total_failing_features < len(failures):
            raise ValueError("a rejection needs at least one listed failure and a total >= the listed count")
        self.failures = list(failures)
        self.total_failing_features = total_failing_features
        shown = ", ".join(f.feature_id or f"#{f.index}" for f in self.failures[:10])
        more = "" if len(self.failures) <= 10 else ", ..."
        super().__init__(
            f"GeoJSON file rejected: {total_failing_features} failing feature(s); "
            f"listed {len(self.failures)}: {shown}{more}"
        )
