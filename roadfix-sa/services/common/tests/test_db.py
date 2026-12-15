"""Unit tests for the declarative base and session factory (no database server needed)."""

from __future__ import annotations

from datetime import datetime

import pytest
from geoalchemy2 import Geometry
from sqlalchemy import ForeignKey, String, event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.schema import CreateTable

from roadfix_common.db import (
    DATABASE_URL_ENV,
    Base,
    create_db_engine,
    create_session_factory,
    database_url,
    session_scope,
    wgs84_geometry,
)


class _Owner(Base):
    __tablename__ = "test_owner"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)


class _Spot(Base):
    __tablename__ = "test_spot"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("test_owner.id"))
    observed_at: Mapped[datetime]
    location = mapped_column(wgs84_geometry("point"), nullable=False)


def test_ddl_uses_naming_convention_timestamptz_and_wgs84_geometry() -> None:
    ddl = str(CreateTable(_Spot.__table__).compile(dialect=postgresql.dialect()))
    assert "observed_at TIMESTAMP WITH TIME ZONE NOT NULL" in ddl
    assert "geometry(POINT,4326)" in ddl
    assert "CONSTRAINT pk_test_spot PRIMARY KEY" in ddl
    assert "CONSTRAINT fk_test_spot_owner_id_test_owner" in ddl
    owner_ddl = str(CreateTable(_Owner.__table__).compile(dialect=postgresql.dialect()))
    assert "CONSTRAINT uq_test_owner_name UNIQUE" in owner_ddl


def test_wgs84_geometry_refuses_unknown_types() -> None:
    column_type = wgs84_geometry("MultiPolygon")
    assert isinstance(column_type, Geometry)
    assert (column_type.geometry_type, column_type.srid) == ("MULTIPOLYGON", 4326)
    with pytest.raises(ValueError):
        wgs84_geometry("CIRCLE")


def test_database_url_from_env_uses_psycopg_driver() -> None:
    url = database_url(env={DATABASE_URL_ENV: "postgresql://roadfix:secret@db:5432/roadfix"})
    assert url.drivername == "postgresql+psycopg"
    assert "secret" not in url.render_as_string(hide_password=True)
    with pytest.raises(RuntimeError, match=DATABASE_URL_ENV):
        database_url(env={})


class _ConnectCaptured(Exception):
    pass


def test_postgres_engine_sets_sast_session_time_zone() -> None:
    engine = create_db_engine("postgresql://roadfix@localhost/roadfix")
    captured: dict[str, object] = {}

    @event.listens_for(engine, "do_connect")
    def _capture(dialect, conn_rec, cargs, cparams):  # type: ignore[no-untyped-def]
        captured.update(cparams)
        raise _ConnectCaptured  # stop before any network connection is attempted

    try:
        assert engine.dialect.driver == "psycopg"
        with pytest.raises(_ConnectCaptured):
            engine.connect()
        assert captured["options"] == "-c timezone=Africa/Johannesburg"
        assert captured["dbname"] == "roadfix"
    finally:
        engine.dispose()


def test_session_scope_commits_and_rolls_back() -> None:
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    _Owner.__table__.create(engine)
    factory = create_session_factory(engine)

    with session_scope(factory) as session:
        session.add(_Owner(id=1, name="SANRAL"))

    with pytest.raises(RuntimeError):
        with session_scope(factory) as session:
            session.add(_Owner(id=2, name="City of Tshwane"))
            session.flush()
            raise RuntimeError("domain change failed")

    with factory() as session:
        assert session.scalars(select(_Owner.name)).all() == ["SANRAL"]
    engine.dispose()
