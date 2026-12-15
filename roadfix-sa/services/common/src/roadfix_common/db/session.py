"""Engine and session factory for PostgreSQL 16 + PostGIS through psycopg 3.

The connection URL comes from the ``ROADFIX_DATABASE_URL`` environment variable (or is
passed in), never from code. Error messages render the URL with the password hidden.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from sqlalchemy import URL, Engine, create_engine, make_url
from sqlalchemy.orm import Session, sessionmaker

DATABASE_URL_ENV = "ROADFIX_DATABASE_URL"
SAST_TIME_ZONE = "Africa/Johannesburg"
_PSYCOPG_DRIVER = "postgresql+psycopg"


def database_url(url: str | URL | None = None, *, env: Mapping[str, str] | None = None) -> URL:
    """Resolve the database URL from ``url`` or ``ROADFIX_DATABASE_URL``.

    A bare ``postgresql://`` URL is pointed at the psycopg 3 driver.
    """
    if url is None:
        raw = (os.environ if env is None else env).get(DATABASE_URL_ENV)
        if not raw:
            raise RuntimeError(f"{DATABASE_URL_ENV} is not set")
        url = raw
    resolved = make_url(url)
    if resolved.drivername in ("postgresql", "postgres"):
        resolved = resolved.set(drivername=_PSYCOPG_DRIVER)
    return resolved


def create_db_engine(url: str | URL | None = None, **engine_kwargs: Any) -> Engine:
    """Create an engine; PostgreSQL connections use the SAST session time zone."""
    resolved = database_url(url)
    if resolved.get_backend_name() == "postgresql":
        connect_args = dict(engine_kwargs.pop("connect_args", {}))
        connect_args.setdefault("options", f"-c timezone={SAST_TIME_ZONE}")
        engine_kwargs["connect_args"] = connect_args
        engine_kwargs.setdefault("pool_pre_ping", True)
    return create_engine(resolved, **engine_kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to ``engine``.

    ``expire_on_commit=False`` keeps loaded objects readable after commit, so a service can
    return the committed record without a second query.
    """
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """One transaction: commits on success, rolls back and re-raises on any error."""
    with factory.begin() as session:
        yield session
