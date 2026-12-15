"""SQLAlchemy 2.x declarative base with GeoAlchemy2 geometry types.

Every service maps its tables on :class:`Base`, so all models share one ``MetaData`` whose
naming convention gives Alembic (``db/migrations``) stable constraint and index names.
Geometries are stored in WGS84 (EPSG:4326), the coordinate system of the GeoJSON exchange
(Requirement 7).
"""

from __future__ import annotations

from datetime import datetime

from geoalchemy2 import Geometry
from sqlalchemy import DateTime, MetaData
from sqlalchemy.orm import DeclarativeBase

WGS84_SRID = 4326

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

_GEOMETRY_TYPES = frozenset(
    {"POINT", "LINESTRING", "MULTILINESTRING", "POLYGON", "MULTIPOLYGON", "GEOMETRY"}
)


class Base(DeclarativeBase):
    """Declarative base for every RoadFix SA table.

    ``Mapped[datetime]`` columns are ``timestamptz``: timestamps are stored as absolute
    instants and read back in SAST by the session time zone set in
    :func:`roadfix_common.db.session.create_db_engine`.
    """

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {datetime: DateTime(timezone=True)}


def wgs84_geometry(geometry_type: str) -> Geometry:
    """A PostGIS geometry column type in WGS84, e.g. ``wgs84_geometry("POINT")``.

    Spatial (GiST) indexes are declared by the Alembic migrations, not created implicitly.
    """
    kind = geometry_type.upper()
    if kind not in _GEOMETRY_TYPES:
        raise ValueError(f"unsupported geometry type {geometry_type!r}; use one of {sorted(_GEOMETRY_TYPES)}")
    return Geometry(geometry_type=kind, srid=WGS84_SRID, spatial_index=False)
