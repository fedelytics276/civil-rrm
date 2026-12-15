"""Geo_Printer: Road_Segment and boundary records to RFC 7946 WGS84 GeoJSON (Requirement 7.6).

The output is the format the Geo_Parser reads (see :mod:`roadfix_geo_io.geojson.parser`): a
FeatureCollection whose Features carry the record identifier as the Feature ``id``, plus
``owner_authority_id`` for each Road_Segment and ``parent_id`` (``null`` on the National node)
for each boundary. Optional boundary fields are written only when set. Geometries are checked
and rewound to the right-hand rule, so the printer never emits invalid GeoJSON; a record whose
geometry is invalid raises ``ValueError``. Coordinates are written with full float precision,
so parse-print-parse keeps them exactly (Requirement 7.7).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from roadfix_geo_io.geojson.geometry import LINEAR_TYPES, POLYGONAL_TYPES, GeometryError, normalise_geometry
from roadfix_geo_io.geojson.models import RoadSegmentRecord
from roadfix_geo_io.hierarchy.models import GeographicUnitRecord

_OPTIONAL_BOUNDARY_FIELDS = ("municipality_type", "district_id", "settlement_area")


def _geometry(value: dict[str, Any] | None, allowed: frozenset[str], record_id: str, field: str) -> dict[str, Any]:
    try:
        return normalise_geometry(value, allowed)
    except GeometryError as error:
        raise ValueError(f"record {record_id!r} has an invalid {field}: {error.message}") from error


def road_segment_feature(segment: RoadSegmentRecord) -> dict[str, Any]:
    # Record fields are written last so a stray same-named extra property cannot override them.
    properties = {**segment.properties, "owner_authority_id": segment.owner_authority_id}
    properties.pop("id", None)
    return {
        "type": "Feature",
        "id": segment.id,
        "geometry": _geometry(segment.geometry, LINEAR_TYPES, segment.id, "geometry"),
        "properties": properties,
    }


def boundary_feature(unit: GeographicUnitRecord) -> dict[str, Any]:
    properties: dict[str, Any] = {**unit.properties}
    properties.pop("id", None)
    properties.update(name=unit.name, level=unit.level.value, parent_id=unit.parent_id)
    for field in _OPTIONAL_BOUNDARY_FIELDS:
        value = getattr(unit, field)
        if value is None:
            properties.pop(field, None)
        else:
            properties[field] = str(value)
    properties.pop("urban_boundary", None)
    if unit.urban_boundary is not None:
        properties["urban_boundary"] = _geometry(unit.urban_boundary, POLYGONAL_TYPES, unit.id, "urban_boundary")
    return {
        "type": "Feature",
        "id": unit.id,
        "geometry": _geometry(unit.boundary, POLYGONAL_TYPES, unit.id, "boundary"),
        "properties": properties,
    }


def print_geojson(
    road_segments: Iterable[RoadSegmentRecord] = (),
    boundaries: Iterable[GeographicUnitRecord] = (),
) -> dict[str, Any]:
    """One FeatureCollection: the Road_Segments, then the boundaries, each in the given order."""
    features = [road_segment_feature(s) for s in road_segments]
    features.extend(boundary_feature(u) for u in boundaries)
    return {"type": "FeatureCollection", "features": features}


def dump_geojson(
    road_segments: Iterable[RoadSegmentRecord] = (),
    boundaries: Iterable[GeographicUnitRecord] = (),
) -> bytes:
    """:func:`print_geojson` as UTF-8 JSON bytes (RFC 7946 section 11), ready to send as a file."""
    document = print_geojson(road_segments, boundaries)
    return json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
