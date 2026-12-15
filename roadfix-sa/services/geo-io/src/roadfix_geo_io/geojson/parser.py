"""Geo_Parser: RFC 7946 WGS84 GeoJSON into Road_Segment and boundary records (Requirements 7.1-7.4).

The file must be a FeatureCollection. Each LineString/MultiLineString feature becomes a
:class:`RoadSegmentRecord`; each Polygon/MultiPolygon feature becomes a
:class:`GeographicUnitRecord` with that geometry as its ``boundary``.

Feature properties (snake_case, matching the stored columns):

* identifier: the Feature ``id`` member, or ``properties.id`` when ``id`` is absent (string or
  integer, at most 100 characters). Identifiers are unique across the whole file.
* Road_Segment: ``owner_authority_id`` (required, a registered Authority).
* boundary: ``parent_id`` (required except on the National node, which has no parent;
  an existing Geographic_Unit or another boundary in the same file), ``name`` and ``level``
  (required to build a Geographic_Unit), and optional ``municipality_type``, ``district_id``,
  ``settlement_area`` and ``urban_boundary`` (a Polygon/MultiPolygon geometry object).
* every other property is kept in the record's ``properties``.

The parser is pure: the caller passes the registered Authority ids and the existing
Geographic_Unit ids. Limits are checked first (:class:`GeoLimitExceeded`): the byte size before
the JSON is decoded, and the feature count before any feature is validated. File-level
problems raise :class:`GeoFileInvalid`. Feature problems are all collected, then raised together
as :class:`GeoFeaturesRejected`. Nothing is returned for a rejected file, so a caller cannot
apply part of one (Requirement 7.5). Hierarchy rules across boundaries (Requirement 1) are
checked later by :func:`roadfix_geo_io.hierarchy.validate_hierarchy` when the load is applied.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from roadfix_common.domain import GeographicLevel
from roadfix_geo_io.geojson.geometry import (
    LINEAR_TYPES,
    POLYGONAL_TYPES,
    GeometryError,
    normalise_geometry,
)
from roadfix_geo_io.geojson.models import (
    MAX_FEATURES,
    MAX_FILE_BYTES,
    MAX_LISTED_FAILURES,
    FeatureFailure,
    FeatureProblem,
    GeoFailureCode,
    GeoFeaturesRejected,
    GeoFileInvalid,
    GeoLimit,
    GeoLimitExceeded,
    RoadSegmentRecord,
)
from roadfix_geo_io.hierarchy.models import GeographicUnitRecord

ID_MAX_LENGTH = 100
ROAD_SEGMENT_FIELDS = ("id", "owner_authority_id")
BOUNDARY_FIELDS = (
    "id",
    "name",
    "level",
    "parent_id",
    "municipality_type",
    "district_id",
    "settlement_area",
    "urban_boundary",
)
# RFC 7946 section 4 removed "crs"; an old-style member is tolerated only when it names WGS84.
WGS84_CRS_NAMES = frozenset(
    {
        "urn:ogc:def:crs:OGC:1.3:CRS84",
        "urn:ogc:def:crs:OGC::CRS84",
        "urn:ogc:def:crs:EPSG::4326",
        "EPSG:4326",
    }
)


@dataclass(frozen=True, slots=True)
class GeoParseResult:
    """An accepted file, records in file order."""

    road_segments: tuple[RoadSegmentRecord, ...]
    boundaries: tuple[GeographicUnitRecord, ...]


def check_file_size(size_bytes: int) -> None:
    """Raise :class:`GeoLimitExceeded` for a file over 200 MB (callers can check Content-Length)."""
    if size_bytes > MAX_FILE_BYTES:
        raise GeoLimitExceeded(GeoLimit.FILE_SIZE, MAX_FILE_BYTES, size_bytes)


def check_feature_count(count: int) -> None:
    if count > MAX_FEATURES:
        raise GeoLimitExceeded(GeoLimit.FEATURE_COUNT, MAX_FEATURES, count)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a valid JSON number")


def _decode(content: bytes | str) -> Any:
    raw = content.encode("utf-8") if isinstance(content, str) else content
    check_file_size(len(raw))
    try:
        # RFC 7946 section 11: UTF-8. A leading byte order mark is ignored.
        return json.loads(raw.decode("utf-8-sig"), parse_constant=_reject_constant)
    except UnicodeDecodeError as error:
        raise GeoFileInvalid(f"the file is not UTF-8 text ({error.reason} at byte {error.start})") from error
    except (ValueError, RecursionError) as error:
        raise GeoFileInvalid(f"the file is not valid JSON ({error})") from error


def _features(document: Any) -> list[Any]:
    if not isinstance(document, dict) or document.get("type") != "FeatureCollection":
        raise GeoFileInvalid('the top-level object must be a GeoJSON FeatureCollection ("type": "FeatureCollection")')
    features = document.get("features")
    if not isinstance(features, list):
        raise GeoFileInvalid('a FeatureCollection must have a "features" array')
    crs = document.get("crs")
    if crs is not None:
        name = crs.get("properties", {}).get("name") if isinstance(crs, dict) else None
        if name not in WGS84_CRS_NAMES:
            raise GeoFileInvalid(f"coordinates must be WGS84 longitude/latitude (RFC 7946); the file declares crs {crs!r}")
    return features


def _problem(code: GeoFailureCode, message: str) -> FeatureProblem:
    return FeatureProblem(code=code, message=message)


def _identifier(feature: dict[str, Any], properties: dict[str, Any]) -> tuple[str | None, list[FeatureProblem]]:
    values = [v for v in (feature.get("id"), properties.get("id")) if v is not None]
    if not values:
        return None, [_problem(GeoFailureCode.MISSING_PROPERTY, "the feature has no identifier (id)")]
    texts: list[str] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, str | int):
            return None, [_problem(GeoFailureCode.INVALID_PROPERTY, f"identifier {value!r} must be a string or integer")]
        texts.append(str(value).strip())
    identifier = texts[0]
    if len(set(texts)) > 1:
        return identifier, [_problem(GeoFailureCode.INVALID_PROPERTY, f"id {texts[0]!r} and properties.id {texts[1]!r} differ")]
    if not identifier or len(identifier) > ID_MAX_LENGTH:
        return None, [_problem(GeoFailureCode.INVALID_PROPERTY, f"identifier must be 1 to {ID_MAX_LENGTH} characters")]
    return identifier, []


@dataclass(slots=True)
class _Draft:
    """A feature after structural checks, before reference checks and record building."""

    index: int
    feature_id: str | None
    properties: dict[str, Any]
    geometry: dict[str, Any] | None
    problems: list[FeatureProblem]
    # From the geometry type even when its coordinates are invalid, so property problems
    # are still reported: ROAD, BOUNDARY or None for an unsupported or missing geometry.
    kind: str | None = None


ROAD = "road_segment"
BOUNDARY = "boundary"


def _kind(geometry: Any) -> str | None:
    kind = geometry.get("type") if isinstance(geometry, dict) else None
    if kind in LINEAR_TYPES:
        return ROAD
    if kind in POLYGONAL_TYPES:
        return BOUNDARY
    return None


def _draft(index: int, feature: Any) -> _Draft:
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        problem = _problem(GeoFailureCode.INVALID_FEATURE, 'each item in "features" must be a GeoJSON Feature')
        return _Draft(index, None, {}, None, [problem])
    properties = feature.get("properties")
    problems: list[FeatureProblem] = []
    if properties is None:
        properties = {}
    elif not isinstance(properties, dict):
        problems.append(_problem(GeoFailureCode.INVALID_FEATURE, "properties must be an object or null"))
        properties = {}
    feature_id, id_problems = _identifier(feature, properties)
    problems.extend(id_problems)
    geometry: dict[str, Any] | None = None
    try:
        geometry = normalise_geometry(feature.get("geometry"))
    except GeometryError as error:
        problems.append(_problem(error.code, error.message))
    return _Draft(index, feature_id, properties, geometry, problems, _kind(feature.get("geometry")))


def _text_property(properties: dict[str, Any], name: str, what: str) -> tuple[str | None, list[FeatureProblem]]:
    """A required string property, stripped; a problem when missing, empty or not a string."""
    value = properties.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, [_problem(GeoFailureCode.MISSING_PROPERTY, f"{what} ({name}) is required")]
    if not isinstance(value, str):
        return None, [_problem(GeoFailureCode.INVALID_PROPERTY, f"{name} must be a string, not {value!r}")]
    return value.strip(), []


def _extra(properties: dict[str, Any], reserved: tuple[str, ...]) -> dict[str, Any]:
    return {k: v for k, v in properties.items() if k not in reserved}


def _validation_problems(error: ValidationError) -> list[FeatureProblem]:
    return [
        _problem(GeoFailureCode.INVALID_PROPERTY, f"{'.'.join(map(str, e['loc'])) or 'feature'}: {e['msg']}")
        for e in error.errors()
    ]


def _road_segment(draft: _Draft, authority_ids: Collection[str]) -> RoadSegmentRecord | None:
    owner, problems = _text_property(draft.properties, "owner_authority_id", "the owning Authority")
    if owner is not None and owner not in authority_ids:
        problems.append(_problem(GeoFailureCode.UNKNOWN_AUTHORITY, f"owning Authority {owner!r} is not registered"))
    draft.problems.extend(problems)
    if draft.problems or draft.feature_id is None or owner is None or draft.geometry is None:
        return None
    try:
        return RoadSegmentRecord(
            id=draft.feature_id,
            owner_authority_id=owner,
            geometry=draft.geometry,
            properties=_extra(draft.properties, ROAD_SEGMENT_FIELDS),
        )
    except ValidationError as error:
        draft.problems.extend(_validation_problems(error))
        return None


def _boundary(draft: _Draft, unit_ids: Collection[str], file_unit_ids: Collection[str]) -> GeographicUnitRecord | None:
    props = draft.properties
    problems: list[FeatureProblem] = []
    name, found = _text_property(props, "name", "the Geographic_Unit name")
    problems.extend(found)
    level, found = _text_property(props, "level", "the Geographic_Unit level")
    problems.extend(found)
    parent_id: str | None = None
    if level != GeographicLevel.NATIONAL.value or props.get("parent_id") is not None:
        parent_id, found = _text_property(props, "parent_id", "the parent Geographic_Unit")
        problems.extend(found)
    if parent_id is not None and parent_id not in unit_ids and parent_id not in file_unit_ids:
        problems.append(
            _problem(GeoFailureCode.UNKNOWN_PARENT, f"parent Geographic_Unit {parent_id!r} does not exist in the hierarchy")
        )
    urban_boundary: dict[str, Any] | None = None
    if props.get("urban_boundary") is not None:
        try:
            urban_boundary = normalise_geometry(props["urban_boundary"], POLYGONAL_TYPES)
        except GeometryError as error:
            problems.append(_problem(error.code, f"urban_boundary: {error.message}"))
    draft.problems.extend(problems)
    if draft.problems or draft.feature_id is None:
        return None
    try:
        return GeographicUnitRecord(
            id=draft.feature_id,
            name=name,
            level=level,
            parent_id=parent_id,
            municipality_type=props.get("municipality_type"),
            district_id=props.get("district_id"),
            settlement_area=props.get("settlement_area"),
            boundary=draft.geometry,
            urban_boundary=urban_boundary,
            properties=_extra(props, BOUNDARY_FIELDS),
        )
    except ValidationError as error:
        draft.problems.extend(_validation_problems(error))
        return None


def parse_geojson(
    content: bytes | str,
    *,
    authority_ids: Collection[str],
    geographic_unit_ids: Collection[str],
) -> GeoParseResult:
    """Parse a whole GeoJSON file or raise a :class:`GeoImportRejected` subclass.

    ``authority_ids`` are the registered Authorities; ``geographic_unit_ids`` the existing
    Geographic_Units. Pass sets for large files.
    """
    features = _features(_decode(content))
    check_feature_count(len(features))
    drafts = [_draft(i, f) for i, f in enumerate(features)]
    # A boundary may name as parent another boundary in the same file (a new Municipality
    # with its Settlement_Areas).
    file_unit_ids = {d.feature_id for d in drafts if d.kind == BOUNDARY and d.feature_id is not None}
    first_index: dict[str, int] = {}
    road_segments: list[RoadSegmentRecord] = []
    boundaries: list[GeographicUnitRecord] = []
    for draft in drafts:
        if draft.feature_id is not None:
            first = first_index.setdefault(draft.feature_id, draft.index)
            if first != draft.index:
                draft.problems.append(
                    _problem(
                        GeoFailureCode.DUPLICATE_ID,
                        f"identifier {draft.feature_id!r} is already used by the feature at index {first}",
                    )
                )
        if draft.kind == ROAD:
            if (segment := _road_segment(draft, authority_ids)) is not None:
                road_segments.append(segment)
        elif draft.kind == BOUNDARY:
            if (unit := _boundary(draft, geographic_unit_ids, file_unit_ids)) is not None:
                boundaries.append(unit)
    failing = [d for d in drafts if d.problems]
    if failing:
        listed = [
            FeatureFailure(index=d.index, feature_id=d.feature_id, problems=tuple(d.problems))
            for d in failing[:MAX_LISTED_FAILURES]
        ]
        raise GeoFeaturesRejected(listed, len(failing))
    return GeoParseResult(road_segments=tuple(road_segments), boundaries=tuple(boundaries))
