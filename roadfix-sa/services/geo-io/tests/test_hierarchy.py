"""Geographic_Hierarchy model, whole-load validation, closure rows and the boundary loader
(Requirements 1.1, 1.2, 1.3, 1.9).

Sample hierarchy: national ZA with the 9 seeded Provinces; in Gauteng a Metro (JHB) and a
District (DC42) with one Local Municipality (GT421), each Metro/Local with an Urban and a Rural
Settlement_Area. The loader tests run against the shared PostGIS fixture.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Connection, text

from roadfix_common.domain import GeographicLevel, MunicipalityType, SettlementArea
from roadfix_db.seed import load_geographic_seed
from roadfix_geo_io.hierarchy import (
    ClosureRow,
    GeographicUnitRecord,
    HierarchyLoadRejected,
    ViolationCode,
    closure_rows,
    load_boundaries,
    validate_hierarchy,
)

PROVINCE_IDS = ("EC", "FS", "GT", "KZN", "LIM", "MP", "NC", "NW", "WC")

SQUARE = {"type": "Polygon", "coordinates": [[[28.0, -26.3], [28.2, -26.3], [28.2, -26.1], [28.0, -26.1], [28.0, -26.3]]]}


def national_and_provinces() -> list[GeographicUnitRecord]:
    return [
        GeographicUnitRecord(id="ZA", name="South Africa", level=GeographicLevel.NATIONAL),
        *(GeographicUnitRecord(id=p, name=p, level=GeographicLevel.PROVINCE, parent_id="ZA") for p in PROVINCE_IDS),
    ]


def municipality(unit_id: str, kind: MunicipalityType, province: str = "GT", **extra) -> GeographicUnitRecord:
    return GeographicUnitRecord(
        id=unit_id,
        name=unit_id,
        level=GeographicLevel.MUNICIPALITY,
        parent_id=province,
        municipality_type=kind,
        **extra,
    )


def settlement(parent: str, area: SettlementArea) -> GeographicUnitRecord:
    return GeographicUnitRecord(
        id=f"{parent}-{area.value[0]}",
        name=f"{parent} {area.value}",
        level=GeographicLevel.SETTLEMENT_AREA,
        parent_id=parent,
        settlement_area=area,
    )


def boundary_load() -> list[GeographicUnitRecord]:
    """Municipalities and Settlement_Areas only, as a boundary load delivers them."""
    return [
        municipality("JHB", MunicipalityType.METRO, boundary=SQUARE),
        settlement("JHB", SettlementArea.URBAN),
        settlement("JHB", SettlementArea.RURAL),
        municipality("DC42", MunicipalityType.DISTRICT),
        municipality("GT421", MunicipalityType.LOCAL, district_id="DC42"),
        settlement("GT421", SettlementArea.URBAN),
        settlement("GT421", SettlementArea.RURAL),
    ]


def full_hierarchy() -> list[GeographicUnitRecord]:
    return [*national_and_provinces(), *boundary_load()]


def _without(unit_id: str):
    return [u for u in full_hierarchy() if u.id != unit_id]


def _codes(violations) -> set[tuple[str | None, ViolationCode]]:
    return {(v.unit_id, v.code) for v in violations}


def test_valid_hierarchy_has_no_violations():
    assert validate_hierarchy(full_hierarchy()) == []


def test_missing_national_node_and_province_count():
    assert _codes(validate_hierarchy(_without("ZA"))) >= {
        (None, ViolationCode.NATIONAL_COUNT),
        ("GT", ViolationCode.MISSING_PARENT),
    }
    assert _codes(validate_hierarchy(_without("WC"))) == {("ZA", ViolationCode.PROVINCE_COUNT)}


def test_municipality_without_province_is_listed():
    units = [
        *national_and_provinces(),
        municipality("JHB", MunicipalityType.METRO, province="XX"),
        settlement("JHB", SettlementArea.URBAN),
        settlement("JHB", SettlementArea.RURAL),
    ]
    assert _codes(validate_hierarchy(units)) == {("JHB", ViolationCode.MISSING_PARENT)}


def test_local_district_rules():
    no_district = _without("GT421") + [municipality("GT421", MunicipalityType.LOCAL)]
    other_province = _without("DC42") + [municipality("DC42", MunicipalityType.DISTRICT, province="NW")]
    metro_as_district = _without("GT421") + [municipality("GT421", MunicipalityType.LOCAL, district_id="JHB")]
    assert _codes(validate_hierarchy(no_district)) == {("GT421", ViolationCode.MISSING_DISTRICT)}
    assert _codes(validate_hierarchy(other_province)) == {("GT421", ViolationCode.INVALID_DISTRICT)}
    assert _codes(validate_hierarchy(metro_as_district)) == {("GT421", ViolationCode.INVALID_DISTRICT)}


def test_metro_and_local_need_one_urban_and_one_rural():
    violations = validate_hierarchy(_without("JHB-R") + [settlement("DC42", SettlementArea.RURAL)])
    assert _codes(violations) == {
        ("JHB", ViolationCode.SETTLEMENT_AREAS),
        ("DC42-R", ViolationCode.WRONG_PARENT_LEVEL),
    }


def test_every_failing_unit_is_listed_once_in_the_rejection():
    units = [u for u in full_hierarchy() if u.id not in {"JHB-U", "GT421-R"}]
    units.append(units[-1])  # duplicate GT421-U
    error = HierarchyLoadRejected(validate_hierarchy(units))
    assert set(error.failing_unit_ids) == {"JHB", "GT421", "GT421-U"}
    assert "JHB" in str(error)


def test_closure_rows_cover_province_tree_and_district_membership():
    rows = set(closure_rows(full_hierarchy()))
    assert ClosureRow("ZA", "ZA", 0) in rows
    assert ClosureRow("ZA", "JHB-U", 3) in rows
    assert ClosureRow("GT", "GT421", 1) in rows
    assert ClosureRow("DC42", "GT421", 1) in rows
    assert ClosureRow("DC42", "GT421-R", 2) in rows
    assert not any(r.ancestor_id == "DC42" and r.descendant_id.startswith("JHB") for r in rows)
    # One row per (ancestor, descendant) pair.
    assert len(rows) == len({(r.ancestor_id, r.descendant_id) for r in rows})


# --- Boundary loader against PostGIS ----------------------------------------------------------


def _stored(connection: Connection) -> tuple[list[tuple], list[tuple]]:
    units = connection.execute(
        text(
            "SELECT id, level, parent_id, municipality_type, district_id, settlement_area,"
            " ST_AsText(boundary) FROM geographic_unit ORDER BY id"
        )
    ).all()
    closure = connection.execute(
        text("SELECT ancestor_id, descendant_id, depth FROM geographic_closure ORDER BY 1, 2")
    ).all()
    return [tuple(u) for u in units], [tuple(c) for c in closure]


@pytest.fixture
def seeded(db_connection: Connection) -> Connection:
    load_geographic_seed(db_connection)
    return db_connection


def test_accepted_load_writes_units_and_rebuilds_closure(seeded: Connection):
    result = load_boundaries(seeded, boundary_load())

    units, closure = _stored(seeded)
    assert result.loaded_unit_count == 7 and result.removed_unit_ids == ()
    assert len(units) == 17
    assert ("JHB", "Municipality", "GT", "Metro", None, None, "POLYGON((28 -26.3,28.2 -26.3,28.2 -26.1,28 -26.1,28 -26.3))") in units
    assert closure == [(r.ancestor_id, r.descendant_id, r.depth) for r in closure_rows(full_hierarchy())]
    assert result.closure_row_count == len(closure)

    # A later load is the current dataset: omitted Municipalities are removed.
    result = load_boundaries(seeded, boundary_load()[:3])
    units, closure = _stored(seeded)
    assert set(result.removed_unit_ids) == {"DC42", "GT421", "GT421-U", "GT421-R"}
    assert {u[0] for u in units} == {"ZA", *PROVINCE_IDS, "JHB", "JHB-U", "JHB-R"}
    assert not any("DC42" in (a, d) for a, d, _ in closure)


def test_rejected_load_lists_failures_and_leaves_hierarchy_unchanged(seeded: Connection):
    load_boundaries(seeded, boundary_load())
    before = _stored(seeded)

    bad = [u for u in boundary_load() if u.id not in {"JHB-U", "DC42"}]
    with pytest.raises(HierarchyLoadRejected) as rejected:
        load_boundaries(seeded, bad)

    assert set(rejected.value.failing_unit_ids) == {"JHB", "GT421"}
    assert _stored(seeded) == before


def test_seed_loader_is_idempotent(db_connection: Connection):
    load_geographic_seed(db_connection)
    load_geographic_seed(db_connection)
    units, closure = _stored(db_connection)
    assert [u[0] for u in units] == sorted(["ZA", *PROVINCE_IDS])
    assert closure == [(r.ancestor_id, r.descendant_id, r.depth) for r in closure_rows(national_and_provinces())]
