"""Alembic environment for the RoadFix SA operational store (PostgreSQL 16 + PostGIS 3).

The database URL is resolved, in order, from:

1. ``config.attributes["connection"]``: an open SQLAlchemy connection supplied by the caller
   (test fixtures). Migrations then run in the caller's transaction.
2. ``config.attributes["roadfix_url"]``: a URL supplied through ``roadfix_db.alembic_config``.
3. ``alembic -x url=...`` on the command line.
4. The ``ROADFIX_DATABASE_URL`` environment variable.

Offline mode (``--sql``) needs no database: it renders PostgreSQL DDL only.
"""

from __future__ import annotations

from logging.config import fileConfig
from typing import Any

from alembic import context
from geoalchemy2 import alembic_helpers
from sqlalchemy import URL, Connection, pool

from roadfix_common.db import Base, create_db_engine, database_url

config = context.config

if config.config_file_name is not None and config.attributes.get("configure_logging", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Shared metadata carries the naming convention (pk_/fk_/uq_/ck_/ix_) used by every migration.
# Every ORM model registers on it, so autogenerate can compare against the mapped schema.
target_metadata = Base.metadata

# Tables owned by the PostGIS extension, never by RoadFix SA migrations.
_EXTENSION_TABLES = frozenset({"spatial_ref_sys", "geography_columns", "geometry_columns"})


def _include_object(obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
    if type_ == "table" and name in _EXTENSION_TABLES:
        return False
    return bool(alembic_helpers.include_object(obj, name, type_, reflected, compare_to))


_CONFIGURE_OPTIONS: dict[str, Any] = {
    "target_metadata": target_metadata,
    "include_object": _include_object,
    "render_item": alembic_helpers.render_item,
    "compare_type": True,
}


def _resolve_url() -> URL:
    explicit = config.attributes.get("roadfix_url") or context.get_x_argument(as_dictionary=True).get("url")
    return database_url(explicit or None)


def run_migrations_offline() -> None:
    """Render the migration DDL as SQL without connecting to a database."""
    context.configure(
        dialect_name="postgresql",
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **_CONFIGURE_OPTIONS,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_with_connection(connection: Connection) -> None:
    context.configure(connection=connection, **_CONFIGURE_OPTIONS)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied: Connection | None = config.attributes.get("connection")
    if supplied is not None:
        _run_with_connection(supplied)
        return
    engine = create_db_engine(_resolve_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            _run_with_connection(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
