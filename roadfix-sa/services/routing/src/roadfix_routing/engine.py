"""Road_Segment matching and the routing decision (Requirements 6.2, 6.3, 6.4).

:func:`find_candidates` reads, for each Incident, every Road_Segment within
:data:`ROUTING_RADIUS_M` of its GPS location with the distance in metres. Both use the
``geography`` type (``ST_DWithin`` / ``ST_Distance`` on the WGS84 spheroid), so distances are
metres on the ground; ``ix_road_segment_geography`` serves the radius search.

:func:`decide_route` is the pure decision on those candidates:

* no candidate: ``no road match`` (6.4);
* otherwise the nearest segment (ties in distance broken by segment id, which only matters
  between segments of the same owner) decides, unless a segment of a *different* owner lies
  within :data:`TIE_TOLERANCE_M` of the shortest distance: ``ambiguous ownership`` (6.3);
* else the Incident goes to the nearest segment's owning Authority (6.2).

Only segments within the 30 m radius take part in the tie check: a segment just beyond 30 m
is not one of the Road_Segments criterion 2 chooses from.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from sqlalchemy import Connection, text

ROUTING_RADIUS_M = 30.0
"""Requirement 6.2: Road_Segments within 30 m of the Incident location are considered."""
TIE_TOLERANCE_M = 1.0
"""Requirement 6.3: distances within 1 m of the shortest count as the same distance."""
_EPSILON_M = 1e-6
"""Absorbs floating-point noise at exactly 1 m apart."""


class RouteKind(StrEnum):
    ASSIGN = "assign"
    AMBIGUOUS_OWNERSHIP = "ambiguous ownership"
    NO_ROAD_MATCH = "no road match"


@dataclass(frozen=True, slots=True)
class SegmentCandidate:
    """A Road_Segment within the routing radius of an Incident."""

    road_segment_id: str
    owner_authority_id: str
    distance_m: float

    def as_detail(self) -> dict[str, object]:
        return {
            "road_segment_id": self.road_segment_id,
            "owner_authority_id": self.owner_authority_id,
            "distance_m": round(self.distance_m, 3),
        }


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """What the Routing_Engine decided for one Incident."""

    kind: RouteKind
    match: SegmentCandidate | None = None
    """The nearest Road_Segment (``ASSIGN``), or ``None``."""
    tied: tuple[SegmentCandidate, ...] = field(default=())
    """For ``AMBIGUOUS_OWNERSHIP``: every segment within 1 m of the shortest distance, nearest first."""

    @property
    def authority_id(self) -> str | None:
        return self.match.owner_authority_id if self.kind is RouteKind.ASSIGN and self.match else None


def _order(candidate: SegmentCandidate) -> tuple[float, str]:
    return candidate.distance_m, candidate.road_segment_id


def decide_route(
    candidates: Iterable[SegmentCandidate],
    *,
    radius_m: float = ROUTING_RADIUS_M,
    tie_tolerance_m: float = TIE_TOLERANCE_M,
) -> RouteDecision:
    """Decide the routing of one Incident from the Road_Segments near it (see the module docstring)."""
    within = sorted((c for c in candidates if c.distance_m <= radius_m), key=_order)
    if not within:
        return RouteDecision(RouteKind.NO_ROAD_MATCH)
    nearest = within[0]
    limit = nearest.distance_m + tie_tolerance_m + _EPSILON_M
    tied = tuple(c for c in within if c.distance_m <= limit)
    if any(c.owner_authority_id != nearest.owner_authority_id for c in tied):
        return RouteDecision(RouteKind.AMBIGUOUS_OWNERSHIP, tied=tied)
    return RouteDecision(RouteKind.ASSIGN, match=nearest)


_CANDIDATES = text(
    """
    SELECT i.id AS incident_id, s.id AS road_segment_id, s.owner_authority_id,
           ST_Distance(s.geometry::geography, i.location::geography) AS distance_m
    FROM incident i
    JOIN road_segment s ON ST_DWithin(s.geometry::geography, i.location::geography, :radius)
    WHERE i.id = ANY(:ids)
    """
)


def find_candidates(
    connection: Connection, incident_ids: Sequence[UUID], *, radius_m: float = ROUTING_RADIUS_M
) -> Mapping[UUID, tuple[SegmentCandidate, ...]]:
    """Road_Segments within ``radius_m`` of each Incident; Incidents without any are absent."""
    found: dict[UUID, list[SegmentCandidate]] = defaultdict(list)
    if not incident_ids:
        return found
    rows = connection.execute(_CANDIDATES, {"ids": list(incident_ids), "radius": radius_m})
    for row in rows:
        found[row.incident_id].append(
            SegmentCandidate(row.road_segment_id, row.owner_authority_id, float(row.distance_m))
        )
    return {incident_id: tuple(sorted(c, key=_order)) for incident_id, c in found.items()}


__all__ = [
    "ROUTING_RADIUS_M",
    "TIE_TOLERANCE_M",
    "RouteDecision",
    "RouteKind",
    "SegmentCandidate",
    "decide_route",
    "find_candidates",
]
