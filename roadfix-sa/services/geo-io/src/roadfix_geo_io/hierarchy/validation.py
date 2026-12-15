"""Whole-hierarchy validation for boundary loads (Requirements 1.1, 1.2, 1.3, 1.9).

:func:`validate_hierarchy` checks a *complete* Geographic_Hierarchy (national node, Provinces,
Municipalities and Settlement_Areas) and returns every broken rule rather than stopping at the
first, so a rejected load can list each failing Geographic_Unit id. It is pure: no database.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable

from roadfix_common.domain import GeographicLevel, MunicipalityType, SettlementArea

from roadfix_geo_io.hierarchy.models import GeographicUnitRecord, HierarchyViolation, ViolationCode

PROVINCE_COUNT = 9

NATIONAL = GeographicLevel.NATIONAL
PROVINCE = GeographicLevel.PROVINCE
MUNICIPALITY = GeographicLevel.MUNICIPALITY
SETTLEMENT = GeographicLevel.SETTLEMENT_AREA

# Municipality types that hold one Urban and one Rural Settlement_Area (Requirement 1.1).
SETTLEMENT_HOSTS = frozenset({MunicipalityType.METRO, MunicipalityType.LOCAL})


def _violation(unit_id: str | None, code: ViolationCode, message: str) -> HierarchyViolation:
    return HierarchyViolation(unit_id=unit_id, code=code, message=message)


def _attribute_errors(unit: GeographicUnitRecord) -> list[str]:
    """Fields present on the wrong level, or missing where the level requires them."""
    errors: list[str] = []
    is_municipality = unit.level is MUNICIPALITY
    if is_municipality and unit.municipality_type is None:
        errors.append("a Municipality needs exactly one Municipality_Type (Metro, District or Local)")
    if not is_municipality and unit.municipality_type is not None:
        errors.append(f"municipality_type is only allowed on a Municipality, not a {unit.level}")
    is_local = unit.municipality_type is MunicipalityType.LOCAL
    if unit.district_id is not None and not is_local:
        errors.append("district_id is only allowed on a Local Municipality")
    is_settlement = unit.level is SETTLEMENT
    if is_settlement and unit.settlement_area is None:
        errors.append("a Settlement_Area needs settlement_area Urban or Rural")
    if not is_settlement and unit.settlement_area is not None:
        errors.append(f"settlement_area is only allowed on a Settlement_Area, not a {unit.level}")
    if unit.level is NATIONAL and unit.parent_id is not None:
        errors.append("the national node has no parent")
    if unit.urban_boundary is not None and unit.municipality_type not in SETTLEMENT_HOSTS:
        errors.append("urban_boundary is only allowed on a Metro or Local Municipality")
    return errors


def _parent_error(unit: GeographicUnitRecord, parent: GeographicUnitRecord) -> str | None:
    """Whether ``parent`` is the right kind of node for ``unit``; ``None`` when it is."""
    if unit.level is PROVINCE and parent.level is not NATIONAL:
        return f"a Province's parent must be the national node, but {parent.id!r} is a {parent.level}"
    if unit.level is MUNICIPALITY and parent.level is not PROVINCE:
        return f"a Municipality's parent must be a Province, but {parent.id!r} is a {parent.level}"
    if unit.level is SETTLEMENT and (
        parent.level is not MUNICIPALITY or parent.municipality_type not in SETTLEMENT_HOSTS
    ):
        kind = parent.municipality_type or parent.level
        return f"a Settlement_Area's parent must be a Metro or Local Municipality, but {parent.id!r} is a {kind}"
    return None


def validate_hierarchy(units: Iterable[GeographicUnitRecord]) -> list[HierarchyViolation]:
    """Every rule the hierarchy breaks, in input order; an empty list means it is valid.

    Rules: exactly 1 national node with exactly 9 Province children; each Municipality has
    exactly one Municipality_Type and one parent Province; each Local Municipality names a
    District Municipality in the same Province; each Metro and Local Municipality has exactly
    one Urban and one Rural Settlement_Area, whose parent is that Municipality.
    """
    records = list(units)
    violations: list[HierarchyViolation] = []

    # Duplicate ids: report once; later rules use the first record with that id.
    by_id: dict[str, GeographicUnitRecord] = {}
    for unit_id, count in Counter(u.id for u in records).items():
        if count > 1:
            violations.append(_violation(unit_id, ViolationCode.DUPLICATE_ID, f"id appears {count} times in the load"))
    for unit in records:
        by_id.setdefault(unit.id, unit)
    nodes = list(by_id.values())

    nationals = [u for u in nodes if u.level is NATIONAL]
    if not nationals:
        violations.append(_violation(None, ViolationCode.NATIONAL_COUNT, "the hierarchy has no national node"))
    elif len(nationals) > 1:
        for national in nationals:
            violations.append(
                _violation(
                    national.id,
                    ViolationCode.NATIONAL_COUNT,
                    f"the hierarchy has {len(nationals)} national nodes; exactly 1 is allowed",
                )
            )
    else:
        national = nationals[0]
        provinces = [u for u in nodes if u.level is PROVINCE and u.parent_id == national.id]
        if len(provinces) != PROVINCE_COUNT:
            violations.append(
                _violation(
                    national.id,
                    ViolationCode.PROVINCE_COUNT,
                    f"the national node has {len(provinces)} Province children; exactly {PROVINCE_COUNT} are required",
                )
            )

    children: defaultdict[str, Counter[SettlementArea]] = defaultdict(Counter)
    for unit in nodes:
        if unit.level is SETTLEMENT and unit.parent_id is not None and unit.settlement_area is not None:
            children[unit.parent_id][unit.settlement_area] += 1

    for unit in nodes:
        for error in _attribute_errors(unit):
            violations.append(_violation(unit.id, ViolationCode.INVALID_ATTRIBUTES, error))

        if unit.level is not NATIONAL:
            parent = by_id.get(unit.parent_id) if unit.parent_id is not None else None
            if parent is None:
                detail = "has no parent" if unit.parent_id is None else f"names parent {unit.parent_id!r}, which is not loaded"
                violations.append(_violation(unit.id, ViolationCode.MISSING_PARENT, f"{unit.level} {detail}"))
            elif (error := _parent_error(unit, parent)) is not None:
                violations.append(_violation(unit.id, ViolationCode.WRONG_PARENT_LEVEL, error))

        if unit.level is MUNICIPALITY and unit.municipality_type is MunicipalityType.LOCAL:
            violations.extend(_district_violations(unit, by_id))

        if unit.level is MUNICIPALITY and unit.municipality_type in SETTLEMENT_HOSTS:
            found = children[unit.id]
            urban, rural = found[SettlementArea.URBAN], found[SettlementArea.RURAL]
            if urban != 1 or rural != 1:
                violations.append(
                    _violation(
                        unit.id,
                        ViolationCode.SETTLEMENT_AREAS,
                        f"a {unit.municipality_type} Municipality needs exactly one Urban and one Rural "
                        f"Settlement_Area; found {urban} Urban and {rural} Rural",
                    )
                )

    return violations


def _district_violations(local: GeographicUnitRecord, by_id: dict[str, GeographicUnitRecord]) -> list[HierarchyViolation]:
    if local.district_id is None:
        return [_violation(local.id, ViolationCode.MISSING_DISTRICT, "a Local Municipality needs a parent District Municipality")]
    district = by_id.get(local.district_id)
    if district is None:
        return [
            _violation(
                local.id,
                ViolationCode.MISSING_DISTRICT,
                f"names District {local.district_id!r}, which is not loaded",
            )
        ]
    if district.level is not MUNICIPALITY or district.municipality_type is not MunicipalityType.DISTRICT:
        kind = district.municipality_type or district.level
        return [
            _violation(
                local.id,
                ViolationCode.INVALID_DISTRICT,
                f"district {district.id!r} is a {kind}, not a District Municipality",
            )
        ]
    if district.parent_id != local.parent_id:
        return [
            _violation(
                local.id,
                ViolationCode.INVALID_DISTRICT,
                f"District {district.id!r} is in Province {district.parent_id!r}, "
                f"not the Local Municipality's Province {local.parent_id!r}",
            )
        ]
    return []
