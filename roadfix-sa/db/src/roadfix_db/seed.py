"""Seed loader for the top of the Geographic_Hierarchy: the national node and 9 Provinces.

The data lives in ``db/seed/geographic_hierarchy.json`` (Province ids are the Municipal
Demarcation Board province codes). Municipalities and Settlement_Areas arrive later through a
boundary load (``roadfix_geo_io.hierarchy.load_boundaries``), which keeps these nodes.

The loader is idempotent: it upserts names, leaves any loaded boundary polygons untouched and
adds the matching ``geographic_closure`` rows if they are missing. It runs in the caller's
transaction; the caller commits.

    ROADFIX_DATABASE_URL=postgresql://... uv run python -m roadfix_db.seed
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from roadfix_common.db import create_db_engine
from roadfix_common.domain import GeographicLevel

SEED_DIR = Path(__file__).resolve().parents[2] / "seed"
GEOGRAPHIC_SEED_FILE = SEED_DIR / "geographic_hierarchy.json"
PROVINCE_COUNT = 9

_UPSERT = text(
    """
    INSERT INTO geographic_unit (id, name, level, parent_id)
    VALUES (:id, :name, :level, :parent_id)
    ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, updated_at = now()
    WHERE geographic_unit.name IS DISTINCT FROM EXCLUDED.name
    """
)
_CLOSURE = text(
    """
    INSERT INTO geographic_closure (ancestor_id, descendant_id, depth)
    VALUES (:ancestor_id, :descendant_id, :depth)
    ON CONFLICT (ancestor_id, descendant_id) DO NOTHING
    """
)


@dataclass(frozen=True, slots=True)
class SeedNode:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class GeographicSeed:
    national: SeedNode
    provinces: tuple[SeedNode, ...]


def _node(raw: Any, where: str) -> SeedNode:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not isinstance(raw.get("name"), str):
        raise ValueError(f"{where} must be an object with string 'id' and 'name'")
    if not raw["id"].strip() or not raw["name"].strip():
        raise ValueError(f"{where} needs a non-empty 'id' and 'name'")
    return SeedNode(id=raw["id"].strip(), name=raw["name"].strip())


def read_geographic_seed(path: Path = GEOGRAPHIC_SEED_FILE) -> GeographicSeed:
    """Parse and check the seed file: 1 national node and exactly 9 distinct Provinces."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("provinces"), list):
        raise ValueError(f"{path}: expected an object with 'national' and a 'provinces' list")
    national = _node(raw.get("national"), "national")
    provinces = tuple(_node(p, f"provinces[{i}]") for i, p in enumerate(raw["provinces"]))
    if len(provinces) != PROVINCE_COUNT:
        raise ValueError(f"{path}: expected {PROVINCE_COUNT} provinces, found {len(provinces)}")
    ids = [national.id, *(p.id for p in provinces)]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: Geographic_Unit ids must be unique")
    return GeographicSeed(national=national, provinces=provinces)


def load_geographic_seed(connection: Connection, seed: GeographicSeed | None = None) -> GeographicSeed:
    """Upsert the national and Province nodes and their closure rows; returns the seed applied."""
    seed = read_geographic_seed() if seed is None else seed
    national = seed.national
    connection.execute(
        _UPSERT,
        [
            {"id": national.id, "name": national.name, "level": GeographicLevel.NATIONAL.value, "parent_id": None},
            *(
                {"id": p.id, "name": p.name, "level": GeographicLevel.PROVINCE.value, "parent_id": national.id}
                for p in seed.provinces
            ),
        ],
    )
    connection.execute(
        _CLOSURE,
        [
            {"ancestor_id": national.id, "descendant_id": national.id, "depth": 0},
            *(
                row
                for p in seed.provinces
                for row in (
                    {"ancestor_id": p.id, "descendant_id": p.id, "depth": 0},
                    {"ancestor_id": national.id, "descendant_id": p.id, "depth": 1},
                )
            ),
        ],
    )
    return seed


def main() -> None:
    engine = create_db_engine()
    try:
        with engine.begin() as connection:
            seed = load_geographic_seed(connection)
    finally:
        engine.dispose()
    print(f"Seeded national node {seed.national.id} and {len(seed.provinces)} Provinces")


__all__ = [
    "GEOGRAPHIC_SEED_FILE",
    "SEED_DIR",
    "GeographicSeed",
    "SeedNode",
    "load_geographic_seed",
    "read_geographic_seed",
]


if __name__ == "__main__":
    main()
