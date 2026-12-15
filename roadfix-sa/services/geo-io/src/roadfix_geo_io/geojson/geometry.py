"""RFC 7946 geometry validation and normalisation for the Geo_Parser and Geo_Printer.

:func:`normalise_geometry` checks one geometry object (type, coordinate structure, WGS84
longitude/latitude range) and returns a clean ``{"type", "coordinates"}`` copy with float
coordinates. Polygon rings are rewound to the RFC 7946 right-hand rule (exterior rings
counterclockwise, holes clockwise). Parsers must accept either winding (RFC 7946 section 3.1.6),
so the parser rewinds rather than rejects; because both the parser and the printer apply the
same rewinding, parse-print-parse keeps coordinates in the same order (Requirement 7.7).
"""

from __future__ import annotations

import math
from typing import Any

from roadfix_geo_io.geojson.models import GeoFailureCode

LINEAR_TYPES = frozenset({"LineString", "MultiLineString"})
POLYGONAL_TYPES = frozenset({"Polygon", "MultiPolygon"})
SUPPORTED_TYPES = LINEAR_TYPES | POLYGONAL_TYPES

Position = list[float]


class GeometryError(ValueError):
    def __init__(self, code: GeoFailureCode, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _invalid(message: str) -> GeometryError:
    return GeometryError(GeoFailureCode.INVALID_GEOMETRY, message)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _position(value: Any) -> Position:
    if not isinstance(value, list) or len(value) not in (2, 3) or not all(_is_number(v) for v in value):
        raise _invalid(f"position {value!r} must be [longitude, latitude] or [longitude, latitude, altitude]")
    position = [float(v) for v in value]
    if not all(math.isfinite(v) for v in position):
        raise _invalid(f"position {value!r} has a non-finite number")
    lon, lat = position[0], position[1]
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        raise GeometryError(
            GeoFailureCode.COORDINATE_OUT_OF_RANGE,
            f"position {value!r} is outside longitude -180 to 180 or latitude -90 to 90",
        )
    return position


def _array(value: Any, what: str, minimum: int = 1) -> list[Any]:
    if not isinstance(value, list) or len(value) < minimum:
        raise _invalid(f"{what} must be an array of at least {minimum} item(s)")
    return value


def _line(value: Any) -> list[Position]:
    return [_position(p) for p in _array(value, "a LineString", minimum=2)]


def _signed_area(ring: list[Position]) -> float:
    """Twice the shoelace area in degrees; positive for a counterclockwise ring."""
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:], strict=False))


def _ring(value: Any, *, exterior: bool) -> list[Position]:
    ring = [_position(p) for p in _array(value, "a linear ring", minimum=4)]
    if ring[0] != ring[-1]:
        raise _invalid("a linear ring must end at the position it starts at")
    area = _signed_area(ring)
    if (exterior and area < 0) or (not exterior and area > 0):
        ring.reverse()
    return ring


def _polygon(value: Any) -> list[list[Position]]:
    rings = _array(value, "a Polygon")
    return [_ring(r, exterior=i == 0) for i, r in enumerate(rings)]


def normalise_geometry(value: Any, allowed: frozenset[str] = SUPPORTED_TYPES) -> dict[str, Any]:
    """A validated copy of ``value``; raises :class:`GeometryError` naming the first problem."""
    if value is None:
        raise GeometryError(GeoFailureCode.UNSUPPORTED_GEOMETRY, "the feature has no geometry")
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        raise _invalid("geometry must be a GeoJSON geometry object with a type")
    kind = value["type"]
    if kind not in allowed:
        names = ", ".join(sorted(allowed))
        raise GeometryError(
            GeoFailureCode.UNSUPPORTED_GEOMETRY, f"geometry type {kind!r} is not supported here; use {names}"
        )
    coordinates = value.get("coordinates")
    if kind == "LineString":
        normalised: list[Any] = _line(coordinates)
    elif kind == "MultiLineString":
        normalised = [_line(c) for c in _array(coordinates, "a MultiLineString")]
    elif kind == "Polygon":
        normalised = _polygon(coordinates)
    else:
        normalised = [_polygon(c) for c in _array(coordinates, "a MultiPolygon")]
    return {"type": kind, "coordinates": normalised}
