"""Geo_Parser, Geo_Printer and export selection (Requirements 7.1, 7.2, 7.3, 7.4, 7.6).

Parser and printer tests are pure. The export tests run against the shared PostGIS fixture
with the seeded hierarchy plus the Johannesburg Metro and its Urban/Rural Settlement_Areas.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import Connection, text

from roadfix_common.domain import GeographicLevel, MunicipalityType, SettlementArea
from roadfix_db.seed import load_geographic_seed
from roadfix_geo_io.geojson import (
    MAX_FEATURES,
    MAX_FILE_BYTES,
    ExportKind,
    ExportScope,
    ExportScopeNotFound,
    GeoFailureCode,
    GeoFeaturesRejected,
    GeoFileInvalid,
    GeoLimit,
    GeoLimitExceeded,
    RoadSegmentRecord,
    check_file_size,
    dump_geojson,
    export_geojson,
    parse_geojson,
    print_geojson,
)
from roadfix_geo_io.hierarchy import GeographicUnitRecord, load_boundaries

AUTHORITIES = {"SANRAL", "JRA"}
UNITS = {"ZA", "GT"}
# Clockwise exterior ring: the parser rewinds it counterclockwise (RFC 7946 right-hand rule).
CLOCKWISE = [[28.0, -26.3], [28.0, -26.1], [28.2, -26.1], [28.2, -26.3], [28.0, -26.3]]
LINE = {"type": "LineString", "coordinates": [[28.05, -26.2], [28.15, -26.2]]}


def road(feature_id, owner="JRA", geometry=LINE, **props):
    return {"type": "Feature", "id": feature_id, "geometry": geometry, "properties": {"owner_authority_id": owner, **props}}


def boundary(feature_id, parent="GT", ring=CLOCKWISE, **props):
    properties = {"name": feature_id, "level": "Municipality", "parent_id": parent, "municipality_type": "Metro", **props}
    return {"type": "Feature", "id": feature_id, "geometry": {"type": "Polygon", "coordinates": [ring]}, "properties": properties}


def collection(*features) -> str:
    return json.dumps({"type": "FeatureCollection", "features": list(features)})


def parse(content):
    return parse_geojson(content, authority_ids=AUTHORITIES, geographic_unit_ids=UNITS)


def failures(content) -> dict[str | None, set[GeoFailureCode]]:
    with pytest.raises(GeoFeaturesRejected) as rejected:
        parse(content)
    return {f.feature_id: {p.code for p in f.problems} for f in rejected.value.failures}


# --- Geo_Parser --------------------------------------------------------------------------------


def test_parses_lines_into_road_segments_and_polygons_into_boundaries():
    multi = {"type": "MultiLineString", "coordinates": [LINE["coordinates"], [[28.1, -26.25], [28.1, -26.15]]]}
    settlement = boundary("JHB-U", parent="JHB", level="Settlement_Area", settlement_area="Urban", municipality_type=None)
    result = parse(
        collection(
            road("N1-01", owner="SANRAL", surface="asphalt"),
            {"type": "Feature", "geometry": multi, "properties": {"id": 7, "owner_authority_id": "JRA"}},
            boundary("JHB", MDB_CODE="JHB"),
            settlement,
        )
    )

    assert result.road_segments == (
        RoadSegmentRecord(id="N1-01", owner_authority_id="SANRAL", geometry=LINE, properties={"surface": "asphalt"}),
        RoadSegmentRecord(id="7", owner_authority_id="JRA", geometry=multi),
    )
    jhb, jhb_u = result.boundaries
    assert (jhb.id, jhb.level, jhb.parent_id, jhb.municipality_type) == ("JHB", GeographicLevel.MUNICIPALITY, "GT", MunicipalityType.METRO)
    assert jhb.properties == {"MDB_CODE": "JHB"}
    assert jhb.boundary == {"type": "Polygon", "coordinates": [CLOCKWISE[::-1]]}
    # A parent defined by another boundary in the same file is accepted.
    assert (jhb_u.parent_id, jhb_u.settlement_area) == ("JHB", SettlementArea.URBAN)


def test_national_boundary_needs_no_parent():
    national = boundary("ZA", parent=None, level="National", municipality_type=None)
    (unit,) = parse(collection(national)).boundaries
    assert unit.level is GeographicLevel.NATIONAL and unit.parent_id is None


def test_each_failing_feature_is_listed_with_its_reasons():
    out_of_range = {"type": "LineString", "coordinates": [[28.0, -26.0], [181.0, -26.0]]}
    open_ring = [[28.0, -26.3], [28.2, -26.3], [28.2, -26.1], [28.0, -26.1]]
    content = collection(
        road("ok"),
        road("point", geometry={"type": "Point", "coordinates": [28.0, -26.0]}),
        road("far", geometry=out_of_range),
        road("no-owner", owner=None),
        road("stranger", owner="ACME"),
        boundary("orphan", parent="XX"),
        boundary("no-parent", parent=None),
        boundary("open", ring=open_ring),
        road("ok"),
    )
    assert failures(content) == {
        "point": {GeoFailureCode.UNSUPPORTED_GEOMETRY},
        "far": {GeoFailureCode.COORDINATE_OUT_OF_RANGE},
        "no-owner": {GeoFailureCode.MISSING_PROPERTY},
        "stranger": {GeoFailureCode.UNKNOWN_AUTHORITY},
        "orphan": {GeoFailureCode.UNKNOWN_PARENT},
        "no-parent": {GeoFailureCode.MISSING_PROPERTY},
        "open": {GeoFailureCode.INVALID_GEOMETRY},
        "ok": {GeoFailureCode.DUPLICATE_ID},
    }


def test_missing_identifier_and_invalid_level_are_reported():
    no_id = road(None)
    bad_level = boundary("B1", level="Town")
    assert failures(collection(no_id, bad_level)) == {
        None: {GeoFailureCode.MISSING_PROPERTY},
        "B1": {GeoFailureCode.INVALID_PROPERTY},
    }


def test_error_lists_first_1000_failures_and_the_total():
    point = {"type": "Point", "coordinates": [28.0, -26.0]}
    with pytest.raises(GeoFeaturesRejected) as rejected:
        parse(collection(*(road(f"p{i}", geometry=point) for i in range(1500))))
    assert len(rejected.value.failures) == 1000
    assert rejected.value.failures[-1].feature_id == "p999"
    assert rejected.value.total_failing_features == 1500


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"type": "Feature", "geometry": null, "properties": {}}',
        '{"type": "FeatureCollection", "features": [{"type": "Feature", "id": "a", "properties": {},'
        ' "geometry": {"type": "LineString", "coordinates": [[NaN, 0], [1, 1]]}}]}',
        json.dumps({"type": "FeatureCollection", "features": [], "crs": {"type": "name", "properties": {"name": "EPSG:3857"}}}),
        b"\xff\xfe not utf-8",
    ],
    ids=["not-json", "not-a-collection", "nan", "non-wgs84-crs", "not-utf8"],
)
def test_file_level_rfc7946_failures_reject_the_file(content):
    with pytest.raises(GeoFileInvalid):
        parse(content)


def test_limits_are_checked_before_parsing():
    check_file_size(MAX_FILE_BYTES)
    with pytest.raises(GeoLimitExceeded) as too_big:
        check_file_size(MAX_FILE_BYTES + 1)
    assert too_big.value.limit is GeoLimit.FILE_SIZE and "200 MB" in str(too_big.value)

    # The features are not valid, but the count is rejected before any feature is checked.
    with pytest.raises(GeoLimitExceeded) as too_many:
        parse(json.dumps({"type": "FeatureCollection", "features": [{}] * (MAX_FEATURES + 1)}))
    assert too_many.value.limit is GeoLimit.FEATURE_COUNT
    assert (too_many.value.maximum, too_many.value.actual) == (MAX_FEATURES, MAX_FEATURES + 1)


# --- Geo_Printer -------------------------------------------------------------------------------


def test_printer_writes_ids_owner_and_parent_and_round_trips():
    urban = {"type": "Polygon", "coordinates": [CLOCKWISE]}
    parsed = parse(
        collection(
            road("N1-01", owner="SANRAL", surface="asphalt"),
            boundary("JHB", urban_boundary=urban),
            boundary("ZA", parent=None, level="National", municipality_type=None),
        )
    )
    printed = json.loads(dump_geojson(parsed.road_segments, parsed.boundaries))

    segment, jhb, national = printed["features"]
    assert printed["type"] == "FeatureCollection"
    assert segment["id"] == "N1-01" and segment["properties"] == {"surface": "asphalt", "owner_authority_id": "SANRAL"}
    assert jhb["id"] == "JHB" and jhb["properties"]["parent_id"] == "GT"
    assert jhb["properties"]["urban_boundary"]["coordinates"] == [CLOCKWISE[::-1]]
    assert national["properties"]["parent_id"] is None
    assert parse(json.dumps(printed)) == parsed


def test_printer_rewinds_rings_and_rejects_invalid_geometry():
    unit = GeographicUnitRecord(
        id="JHB",
        name="Johannesburg",
        level=GeographicLevel.MUNICIPALITY,
        parent_id="GT",
        municipality_type=MunicipalityType.METRO,
        boundary={"type": "Polygon", "coordinates": [CLOCKWISE]},
    )
    (feature,) = print_geojson(boundaries=[unit])["features"]
    assert feature["geometry"]["coordinates"] == [CLOCKWISE[::-1]]

    point = RoadSegmentRecord(id="x", owner_authority_id="JRA", geometry={"type": "Point", "coordinates": [0, 0]})
    with pytest.raises(ValueError, match="invalid geometry"):
        print_geojson(road_segments=[point])
    with pytest.raises(ValueError, match="invalid boundary"):
        print_geojson(boundaries=[unit.model_copy(update={"boundary": None})])


# --- Export selection against PostGIS ----------------------------------------------------------

JHB_SQUARE = {"type": "Polygon", "coordinates": [[[28.0, -26.3], [28.2, -26.3], [28.2, -26.1], [28.0, -26.1], [28.0, -26.3]]]}
JHB_URBAN = {"type": "Polygon", "coordinates": [[[28.05, -26.25], [28.15, -26.25], [28.15, -26.15], [28.05, -26.15], [28.05, -26.25]]]}
SEGMENTS = {
    "M1": ("JRA", [[28.06, -26.2], [28.12, -26.2]]),  # inside Johannesburg
    "N1": ("SANRAL", [[27.9, -26.2], [28.1, -26.2]]),  # crosses the Johannesburg boundary
    "N2": ("SANRAL", [[18.4, -33.9], [18.5, -33.95]]),  # Cape Town, outside every boundary
}


@pytest.fixture
def exportable(db_connection: Connection) -> Connection:
    load_geographic_seed(db_connection)
    jhb = dict(name="Johannesburg", level=GeographicLevel.MUNICIPALITY, parent_id="GT")
    load_boundaries(
        db_connection,
        [
            GeographicUnitRecord(id="JHB", municipality_type=MunicipalityType.METRO, boundary=JHB_SQUARE, **jhb),
            GeographicUnitRecord(
                id="JHB-U",
                name="Johannesburg Urban",
                level=GeographicLevel.SETTLEMENT_AREA,
                parent_id="JHB",
                settlement_area=SettlementArea.URBAN,
                boundary=JHB_URBAN,
                properties={"source": "MDB 2021"},
            ),
            GeographicUnitRecord(
                id="JHB-R", name="Johannesburg Rural", level=GeographicLevel.SETTLEMENT_AREA,
                parent_id="JHB", settlement_area=SettlementArea.RURAL,
            ),
        ],
    )
    db_connection.execute(
        text("INSERT INTO authority (id, name, authority_type, geographic_unit_id) VALUES (:id, :name, :kind, :unit)"),
        [
            {"id": "SANRAL", "name": "SANRAL", "kind": "SANRAL", "unit": "ZA"},
            {"id": "JRA", "name": "Johannesburg Roads Agency", "kind": "metro road agency", "unit": "JHB"},
        ],
    )
    db_connection.execute(
        text(
            "INSERT INTO road_segment (id, owner_authority_id, geometry, properties) VALUES"
            " (:id, :owner, ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326), CAST(:properties AS jsonb))"
        ),
        [
            {"id": i, "owner": owner, "geometry": json.dumps({"type": "LineString", "coordinates": c}), "properties": "{}"}
            for i, (owner, c) in SEGMENTS.items()
        ],
    )
    return db_connection


def _ids(document) -> list[str]:
    return [f["id"] for f in document["features"]]


def test_export_selects_records_for_nation_unit_and_authority(exportable: Connection):
    roads, units = ExportKind.ROAD_SEGMENTS, ExportKind.BOUNDARIES
    assert _ids(export_geojson(exportable, roads, ExportScope.nation())) == ["M1", "N1", "N2"]
    assert _ids(export_geojson(exportable, roads, ExportScope.geographic_unit("JHB"))) == ["M1", "N1"]
    assert _ids(export_geojson(exportable, roads, ExportScope.authority("SANRAL"))) == ["N1", "N2"]
    assert _ids(export_geojson(exportable, units, ExportScope.nation())) == ["JHB", "JHB-U"]
    assert _ids(export_geojson(exportable, units, ExportScope.geographic_unit("JHB-U"))) == ["JHB-U"]
    assert _ids(export_geojson(exportable, units, ExportScope.authority("JRA"))) == ["JHB", "JHB-U"]
    with pytest.raises(ExportScopeNotFound):
        export_geojson(exportable, roads, ExportScope.geographic_unit("XX"))
    with pytest.raises(ExportScopeNotFound):
        export_geojson(exportable, units, ExportScope.authority("ACME"))


def test_exported_file_parses_back_to_the_stored_records(exportable: Connection):
    roads = export_geojson(exportable, ExportKind.ROAD_SEGMENTS, ExportScope.nation())
    units = export_geojson(exportable, ExportKind.BOUNDARIES, ExportScope.nation())
    unit_ids = set(exportable.execute(text("SELECT id FROM geographic_unit")).scalars())

    parsed_roads = parse_geojson(json.dumps(roads), authority_ids=AUTHORITIES, geographic_unit_ids=unit_ids)
    parsed_units = parse_geojson(json.dumps(units), authority_ids=AUTHORITIES, geographic_unit_ids=unit_ids)

    assert {s.id: (s.owner_authority_id, s.geometry["coordinates"]) for s in parsed_roads.road_segments} == SEGMENTS
    jhb, jhb_u = parsed_units.boundaries
    assert (jhb.parent_id, jhb.municipality_type, jhb.boundary) == ("GT", MunicipalityType.METRO, JHB_SQUARE)
    assert (jhb_u.parent_id, jhb_u.properties, jhb_u.boundary) == ("JHB", {"source": "MDB 2021"}, JHB_URBAN)
