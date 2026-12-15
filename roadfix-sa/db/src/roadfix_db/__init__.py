"""Programmatic access to the RoadFix SA Alembic migrations in ``db/migrations``.

Test fixtures and deployment jobs call :func:`upgrade` instead of shelling out to the
``alembic`` CLI. The database URL is passed in or read from ``ROADFIX_DATABASE_URL``; it
is never stored in ``alembic.ini``.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection

DB_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = DB_ROOT / "alembic.ini"
MIGRATIONS_DIR = DB_ROOT / "migrations"

URL_ATTRIBUTE = "roadfix_url"
CONNECTION_ATTRIBUTE = "connection"


def alembic_config(url: str | URL | None = None, *, connection: Connection | None = None) -> Config:
    """Alembic ``Config`` for ``db/migrations``.

    ``connection`` (an open SQLAlchemy connection) wins over ``url``; with neither,
    ``migrations/env.py`` falls back to ``-x url=`` and then ``ROADFIX_DATABASE_URL``.
    """
    if not MIGRATIONS_DIR.is_dir():
        raise RuntimeError(f"Alembic migrations not found at {MIGRATIONS_DIR}")
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    if url is not None:
        # Held as an attribute, not a main option, so '%' in passwords needs no escaping
        # and the URL never passes through ConfigParser.
        config.attributes[URL_ATTRIBUTE] = url
    if connection is not None:
        config.attributes[CONNECTION_ATTRIBUTE] = connection
    return config


def upgrade(
    url: str | URL | None = None,
    revision: str = "head",
    *,
    connection: Connection | None = None,
) -> None:
    """Run ``alembic upgrade <revision>``.

    With ``connection``, the migration runs inside the caller's transaction and the caller
    commits; otherwise env.py opens its own connection and commits.
    """
    command.upgrade(alembic_config(url, connection=connection), revision)


def downgrade(
    url: str | URL | None = None,
    revision: str = "base",
    *,
    connection: Connection | None = None,
) -> None:
    """Run ``alembic downgrade <revision>``."""
    command.downgrade(alembic_config(url, connection=connection), revision)


__all__ = [
    "ALEMBIC_INI",
    "CONNECTION_ATTRIBUTE",
    "MIGRATIONS_DIR",
    "URL_ATTRIBUTE",
    "alembic_config",
    "downgrade",
    "upgrade",
]
