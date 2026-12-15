"""Import apply for the Road_Ownership_Map and boundaries, and the /geo endpoints
(Requirements 6.1, 7.5, 7.8, 7.9).

Database tests run against the shared PostGIS fixture with the seeded national and Province
nodes and three registered Authorities.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl, AccessDenied, Role, RoleBinding, principal_for
from roadfix_common.clock import SAST, ManualClock
from roadfix_db.seed import load_geographic_seed
from roadfix_geo_io.api import create_geo_router
from roadfix_geo_io.geojson import GeoFeaturesRejected, GeoFileInvalid
from roadfix_geo_io.hierarchy import HierarchyLoadRejected
from roadfix_geo_io.importer import BoundariesLoaded, GeoExchangeService, RecordCounts, same_geometry
from roadfix_geo_io.ownership import OwnershipViolationCode, check_single_owner

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
ADMIN = principal_for("admin-1", [RoleBinding(Role.PLATFORM_ADMINISTRATOR)], mfa=True)
MANAGER = principal_for("rm-jra", [RoleBinding(Role.ROADS_MANAGER, authority_id="JRA")], mfa=True)
SQUARE = [[28.0, -26.3], [28.2, -26.3], [28.2, -26.1], [28.0, -26.1], [28.0, -26.3]]
EAST = [[28.3, -26.3], [28.5, -26.3], [28.5, -26.1], [28.3, -26.1], [28.3, -26.3]]


def road(feature_id: str, owner: str, coordinates: list[list[float]], **props: Any) -> dict[str, Any]:
    return {
        "type": "Feature",
        "id": feature_id,
        "geometry": {"type": "LineString", "coordinates": coordinates},
        "properties": {"owner_authority_id": owner, **props},
    }


def unit(feature_id: str, parent: str, ring: list[list[float]], **props: Any) -> dict[str, Any]:
    return {
        "type": "Feature",
        "id": feature_id,
        "geometry": {"type": "Polygon", "coordinates": [ring]},
        "properties": {"parent_id": parent, **props},
    }


def metro(code: str, name: str, ring: list[list[float]], *, areas: tuple[str, ...] = ("Urban", "Rural")) -> list[dict[str, Any]]:
    features = [unit(code, "GT", ring, name=name, level="Municipality", municipality_type="Metro")]
    features += [
        unit(f"{code}-{a[0]}", code, ring, name=f"{name} {a}", level="Settlement_Area", settlement_area=a) for a in areas
    ]
    return features


def collection(*features: dict[str, Any]) -> str:
    return json.dumps({"type": "FeatureCollection", "features": list(features)})


ROADS = {
    "M1": ("JRA", [[28.06, -26.2], [28.12, -26.2]]),
    "N1": ("SANRAL", [[27.9, -26.2], [28.1, -26.2]]),
    "N2": ("SANRAL", [[18.4, -33.9], [18.5, -33.95]]),
}


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    load_geographic_seed(db_connection)
    db_connection.execute(
        text("INSERT INTO authority (id, name, authority_type) VALUES (:id, :name, :kind)"),
        [
            {"id": "SANRAL", "name": "SANRAL", "kind": "SANRAL"},
            {"id": "JRA", "name": "Johannesburg Roads Agency", "kind": "metro road agency"},
            {"id": "GDRT", "name": "Gauteng Roads and Transport", "kind": "provincial roads department"},
        ],
    )
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def events() -> list[BoundariesLoaded]:
    return []


@pytest.fixture
def service(factory: sessionmaker[Session], events: list[BoundariesLoaded]) -> GeoExchangeService:
    return GeoExchangeService(factory, AccessControl(factory, AuditLog(ManualClock(START))), on_boundaries_loaded=events.append)


def _entries(factory: sessionmaker[Session], record_type: str) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT actor, action_type, record_id, previous_value, new_value, occurred_at FROM audit_log"
                " WHERE record_type = :t ORDER BY id"
            ),
            {"t": record_type},
        ).all()


def _snapshot(factory: sessionmaker[Session]) -> tuple[list[tuple], list[tuple], int, int]:
    with factory() as session:
        segments = session.execute(
            text("SELECT id, owner_authority_id, ST_AsText(geometry), properties, updated_at FROM road_segment ORDER BY id")
        ).all()
        units = session.execute(
            text("SELECT id, name, parent_id, ST_AsText(boundary), updated_at FROM geographic_unit ORDER BY id")
        ).all()
        closure = session.execute(text("SELECT count(*) FROM geographic_closure")).scalar_one()
        audit = session.execute(text("SELECT count(*) FROM audit_log")).scalar_one()
    return [tuple(r) for r in segments], [tuple(r) for r in units], closure, audit


# --- Single-owner invariant ------------------------------------------------------------------------


def test_single_owner_check_rejects_zero_multiple_and_unknown_owners():
    violations = check_single_owner(
        [("a", "JRA"), ("a", "SANRAL"), ("b", None), ("c", "ACME"), ("d", "JRA"), ("d", "JRA")],
        {"JRA", "SANRAL"},
    )
    assert [(v.road_segment_id, v.code) for v in violations] == [
        ("a", OwnershipViolationCode.MULTIPLE_OWNERS),
        ("b", OwnershipViolationCode.NO_OWNER),
        ("c", OwnershipViolationCode.UNKNOWN_AUTHORITY),
    ]


def test_same_geometry_uses_the_round_trip_tolerance():
    line = {"type": "LineString", "coordinates": [[28.0, -26.0], [28.1, -26.0]]}
    assert same_geometry(line, {"type": "LineString", "coordinates": [[28.00000005, -26.0], [28.1, -26.0]]})
    assert not same_geometry(line, {"type": "LineString", "coordinates": [[28.0000002, -26.0], [28.1, -26.0]]})
    assert not same_geometry(line, {"type": "MultiLineString", "coordinates": [line["coordinates"]]})
    assert same_geometry(None, None) and not same_geometry(line, None)


# --- Road_Ownership_Map import ---------------------------------------------------------------------


def test_road_import_counts_records_and_audits_each_changed_segment(
    service: GeoExchangeService, factory: sessionmaker[Session], events: list[BoundariesLoaded]
):
    first = service.import_geojson(ADMIN, collection(*(road(i, o, c) for i, (o, c) in ROADS.items())))
    assert first.road_segments == RecordCounts(added=3) and first.boundaries == RecordCounts()
    assert [(e.action_type, e.record_id, e.previous_value, e.new_value["owner_authority_id"]) for e in _entries(factory, "road_segment")] == [
        ("create", "M1", None, "JRA"),
        ("create", "N1", None, "SANRAL"),
        ("create", "N2", None, "SANRAL"),
    ]

    second = service.import_geojson(
        ADMIN,
        collection(
            road("M1", "JRA", [[28.06000001, -26.2], [28.12, -26.2]]),  # within 0.0000001 degrees: unchanged
            road("N1", "GDRT", ROADS["N1"][1]),  # owner changed
            road("N2", "SANRAL", [[18.4, -33.9], [18.6, -33.95]]),  # geometry changed
            road("R21", "GDRT", [[28.2, -26.1], [28.25, -26.0]]),  # new
        ),
    )
    assert second.road_segments == RecordCounts(added=1, changed=2, unchanged=1)
    with factory() as session:
        owners = dict(session.execute(text("SELECT id, owner_authority_id FROM road_segment")).all())
    assert owners == {"M1": "JRA", "N1": "GDRT", "N2": "SANRAL", "R21": "GDRT"}

    later = _entries(factory, "road_segment")[3:]
    assert [(e.actor, e.action_type, e.record_id, e.previous_value) for e in later] == [
        ("admin-1", "change", "N1", {"owner_authority_id": "SANRAL"}),
        ("admin-1", "change", "N2", {"owner_authority_id": "SANRAL"}),
        ("admin-1", "create", "R21", None),
    ]
    assert later[0].new_value == {
        "owner_authority_id": "GDRT",
        "changed_fields": ["owner_authority_id"],
        "import_id": str(second.import_id),
    }
    assert later[1].new_value["changed_fields"] == ["geometry"]
    assert all(e.occurred_at == START for e in later)

    summary = _entries(factory, "geo_import")[-1]
    assert summary.record_id == str(second.import_id)
    assert summary.new_value["road_segments"] == {"added": 1, "changed": 2, "unchanged": 1}
    assert events == []


def test_rejected_files_leave_every_record_unchanged(service: GeoExchangeService, factory: sessionmaker[Session]):
    service.import_geojson(ADMIN, collection(*(road(i, o, c) for i, (o, c) in ROADS.items()), *metro("JHB", "Johannesburg", SQUARE)))
    before = _snapshot(factory)

    with pytest.raises(GeoFeaturesRejected):
        service.import_geojson(ADMIN, collection(road("N1", "GDRT", ROADS["N1"][1]), road("N2", "ACME", ROADS["N2"][1])))
    with pytest.raises(GeoFileInvalid):
        service.import_geojson(ADMIN, "{not json")
    # The valid road change is written before the boundary load is rejected; both roll back.
    with pytest.raises(HierarchyLoadRejected) as rejected:
        service.import_geojson(
            ADMIN, collection(road("N1", "GDRT", ROADS["N1"][1]), *metro("EKU", "Ekurhuleni", EAST, areas=("Urban",)))
        )
    assert "EKU" in rejected.value.failing_unit_ids

    assert _snapshot(factory) == before


def test_boundary_import_counts_changes_and_calls_the_boundary_hook(
    service: GeoExchangeService, factory: sessionmaker[Session], events: list[BoundariesLoaded]
):
    first = service.import_geojson(ADMIN, collection(*metro("JHB", "Johannesburg", SQUARE)))
    assert first.boundaries == RecordCounts(added=3) and first.road_segments == RecordCounts()
    assert len(events) == 1 and events[0].added_unit_ids == ("JHB", "JHB-U", "JHB-R")
    assert (events[0].import_id, events[0].applied_by, events[0].applied_at) == (first.import_id, "admin-1", START)

    again = service.import_geojson(ADMIN, collection(*metro("JHB", "Johannesburg", SQUARE)))
    assert again.boundaries == RecordCounts(unchanged=3)
    assert len(events) == 1  # nothing changed, so no re-assignment is triggered

    renamed = service.import_geojson(ADMIN, collection(*metro("JHB", "City of Johannesburg", SQUARE)))
    assert renamed.boundaries == RecordCounts(changed=3)
    assert events[-1].changed_unit_ids == ("JHB", "JHB-U", "JHB-R")
    change = _entries(factory, "geographic_unit")[-3]
    assert (change.action_type, change.record_id) == ("change", "JHB")
    assert change.previous_value == {"name": "Johannesburg"}
    assert change.new_value["name"] == "City of Johannesburg"

    # The load is the whole dataset: Johannesburg, left out, is removed.
    replaced = service.import_geojson(ADMIN, collection(*metro("EKU", "Ekurhuleni", EAST)))
    assert replaced.boundaries == RecordCounts(added=3)
    assert replaced.removed_geographic_unit_ids == ("JHB", "JHB-R", "JHB-U")
    assert events[-1].removed_unit_ids == ("JHB", "JHB-R", "JHB-U")


def test_failing_boundary_hook_does_not_undo_the_import(factory: sessionmaker[Session]):
    def broken(_: BoundariesLoaded) -> None:
        raise RuntimeError("queue unavailable")

    service = GeoExchangeService(factory, AccessControl(factory, AuditLog(ManualClock(START))), on_boundaries_loaded=broken)
    assert service.import_geojson(ADMIN, collection(*metro("JHB", "Johannesburg", SQUARE))).boundaries.added == 3
    with factory() as session:
        assert session.execute(text("SELECT count(*) FROM geographic_unit WHERE id LIKE 'JHB%'")).scalar_one() == 3


def test_only_platform_administrators_import_and_export(service: GeoExchangeService, factory: sessionmaker[Session]):
    with pytest.raises(AccessDenied):
        service.import_geojson(MANAGER, collection(road("M1", "JRA", ROADS["M1"][1])))
    denied = _entries(factory, "geo_exchange")
    assert [(e.actor, e.action_type, e.record_id) for e in denied] == [("rm-jra", "rejected attempt", "import")]
    with factory() as session:
        assert session.execute(text("SELECT count(*) FROM road_segment")).scalar_one() == 0


# --- HTTP endpoints --------------------------------------------------------------------------------


@pytest.fixture
def client(service: GeoExchangeService) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(create_geo_router(service, current_principal=lambda: ADMIN))
    with TestClient(app) as test_client:
        yield test_client


def test_import_endpoint_returns_counts_or_the_failures(client: TestClient):
    body = collection(*(road(i, o, c) for i, (o, c) in ROADS.items()), *metro("JHB", "Johannesburg", SQUARE))
    response = client.post("/geo/import", content=body, headers={"Content-Type": "application/geo+json"})
    assert response.status_code == 200
    result = response.json()
    assert result["road_segments"] == {"added": 3, "changed": 0, "unchanged": 0}
    assert result["boundaries"] == {"added": 3, "changed": 0, "unchanged": 0}
    assert result["applied_by"] == "admin-1"

    rejected = client.post("/geo/import", content=collection(road("N9", "ACME", ROADS["N2"][1])))
    assert rejected.status_code == 422
    detail = rejected.json()["detail"]
    assert detail["error"] == "invalid_features" and detail["total_failing_features"] == 1
    assert detail["failures"][0]["feature_id"] == "N9"
    assert detail["failures"][0]["problems"][0]["code"] == "unknown_authority"

    too_large = client.post("/geo/import", content=b"{}", headers={"Content-Length": str(200 * 1024 * 1024 + 1)})
    assert too_large.status_code == 413 and too_large.json()["detail"]["limit"] == "file_size"


def test_export_endpoint_returns_geojson_for_the_selected_scope(client: TestClient):
    client.post("/geo/import", content=collection(*(road(i, o, c) for i, (o, c) in ROADS.items())))
    response = client.get("/geo/export", params={"kind": "road_segments", "authority_id": "SANRAL"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/geo+json")
    document = response.json()
    assert [(f["id"], f["properties"]["owner_authority_id"]) for f in document["features"]] == [
        ("N1", "SANRAL"),
        ("N2", "SANRAL"),
    ]
    assert client.get("/geo/export", params={"kind": "boundaries", "authority_id": "ACME"}).status_code == 404
    both = client.get("/geo/export", params={"kind": "boundaries", "authority_id": "JRA", "geographic_unit_id": "GT"})
    assert both.status_code == 422


def test_endpoints_deny_other_roles(service: GeoExchangeService):
    app = FastAPI()
    app.include_router(create_geo_router(service, current_principal=lambda: MANAGER))
    with TestClient(app) as client:
        assert client.post("/geo/import", content=collection()).status_code == 403
        assert client.get("/geo/export", params={"kind": "road_segments"}).status_code == 403
