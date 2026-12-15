"""Closure-table rows for a validated Geographic_Hierarchy.

``geographic_closure`` holds one (ancestor, descendant, depth) row per pair, with ``depth`` the
shortest path length (0 for the node itself). It covers the Province tree (national ->
Province -> Municipality -> Settlement_Area) and the District membership of Local
Municipalities: a District is an ancestor of each of its Local Municipalities (depth 1) and of
their Settlement_Areas (depth 2), so a District subtree sum equals the sum over its Locals
(design: Roll-up aggregation model).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from roadfix_geo_io.hierarchy.models import GeographicUnitRecord


@dataclass(frozen=True, slots=True, order=True)
class ClosureRow:
    ancestor_id: str
    descendant_id: str
    depth: int


def closure_rows(units: Iterable[GeographicUnitRecord]) -> list[ClosureRow]:
    """Closure rows for a hierarchy that passed :func:`validate_hierarchy`, sorted.

    Raises ``ValueError`` on a parent cycle, which a validated hierarchy cannot contain.
    """
    by_id = {u.id: u for u in units}
    depths: dict[tuple[str, str], int] = {}

    def add(ancestor: str, descendant: str, depth: int) -> None:
        key = (ancestor, descendant)
        if key not in depths or depth < depths[key]:
            depths[key] = depth

    for unit in by_id.values():
        node, depth, seen = unit, 0, set()
        while node is not None:
            if node.id in seen:
                raise ValueError(f"parent cycle through Geographic_Unit {node.id!r}")
            seen.add(node.id)
            add(node.id, unit.id, depth)
            node = by_id.get(node.parent_id) if node.parent_id is not None else None
            depth += 1

    children: dict[str, list[str]] = {}
    for unit in by_id.values():
        if unit.parent_id is not None:
            children.setdefault(unit.parent_id, []).append(unit.id)
    for unit in by_id.values():
        if unit.district_id is None:
            continue
        add(unit.district_id, unit.id, 1)
        for child_id in children.get(unit.id, ()):
            add(unit.district_id, child_id, 2)

    return sorted(ClosureRow(a, d, depth) for (a, d), depth in depths.items())
