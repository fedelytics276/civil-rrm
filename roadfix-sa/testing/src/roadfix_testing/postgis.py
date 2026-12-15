"""pytest plugin: a disposable PostgreSQL 16 + PostGIS 3 database migrated to Alembic head.

Fixtures (all loaded through the root ``conftest.py``):

``postgis_server_url`` (session)
    URL of a server where the user may create databases. By default a ``postgis/postgis``
    container is started through Testcontainers and removed at the end of the session. Set
    ``ROADFIX_TEST_DATABASE_URL`` to reuse an external server instead. Without Docker and
    without that variable, every test that needs the database is skipped with the reason;
    set ``ROADFIX_TEST_REQUIRE_POSTGIS=1`` (CI) to turn the skip into an error.
``postgis_url`` (session)
    A throw-away database on that server, created once per session and upgraded to Alembic
    ``head``; dropped at the end. The database named in the server URL is never migrated.
``postgis_engine`` (session)
    Engine for ``postgis_url`` (SAST session time zone, see ``roadfix_common.db``).
``db_connection`` (function)
    A connection inside a transaction that is rolled back after the test.
``db_session`` (function)
    An ORM ``Session`` on ``db_connection``. ``session.commit()`` only releases a SAVEPOINT,
    so committed work is still rolled back after the test.

Hypothesis runs every example of a ``@given`` test inside one call of the test function, so
function-scoped fixtures are *not* reset between examples. Open the transaction per example
in the test body instead::

    @given(...)
    def test_something(postgis_engine, ...):
        with rollback_session(postgis_engine) as session:   # or rollback_connection(...)
            ...

When examples share per-test setup held on ``db_connection``, wrap each example in
``rollback_savepoint(db_connection)`` and suppress Hypothesis's
``HealthCheck.function_scoped_fixture`` for that test, since the reset is now explicit.
"""

from __future__ import annotations

import os
import secrets
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

import pytest
from alembic import command
from sqlalchemy import URL, Connection, Engine, pool, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from roadfix_common.db import create_db_engine, database_url
from roadfix_db import alembic_config

TEST_DATABASE_URL_ENV = "ROADFIX_TEST_DATABASE_URL"
POSTGIS_IMAGE_ENV = "ROADFIX_TEST_POSTGIS_IMAGE"
REQUIRE_POSTGIS_ENV = "ROADFIX_TEST_REQUIRE_POSTGIS"
DEFAULT_POSTGIS_IMAGE = "postgis/postgis:16-3.4"
TEST_DATABASE_PREFIX = "roadfix_test_"

_CONTAINER_USER = "roadfix"
_CONTAINER_DB = "postgres"
_READY_TIMEOUT_S = 120.0


# --- Per-test and per-example rollback helpers -------------------------------------------------


@contextmanager
def rollback_connection(engine: Engine) -> Iterator[Connection]:
    """A new connection inside a transaction that is rolled back on exit."""
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            if transaction.is_active:
                transaction.rollback()


@contextmanager
def rollback_savepoint(connection: Connection) -> Iterator[Connection]:
    """A SAVEPOINT on an open transaction, rolled back on exit.

    Also recovers the outer transaction after a database error inside the block.
    """
    savepoint = connection.begin_nested()
    try:
        yield connection
    finally:
        if savepoint.is_active:
            savepoint.rollback()


@contextmanager
def rollback_session(bind: Engine | Connection) -> Iterator[Session]:
    """An ORM session whose work, committed or not, is rolled back on exit.

    With an ``Engine`` the session gets its own rolled-back connection; with a ``Connection``
    it works inside a SAVEPOINT on that connection's transaction. Either way the session
    joins with ``join_transaction_mode="create_savepoint"``, so code under test may call
    ``commit()`` and ``rollback()`` freely.
    """
    with ExitStack() as stack:
        if isinstance(bind, Engine):
            connection = stack.enter_context(rollback_connection(bind))
        else:
            connection = stack.enter_context(rollback_savepoint(bind))
        session = Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
        stack.callback(session.close)
        yield session


# --- Server, database and engine ---------------------------------------------------------------


def _unavailable(reason: str) -> None:
    if os.environ.get(REQUIRE_POSTGIS_ENV, "").strip().lower() in {"1", "true", "yes"}:
        pytest.fail(f"{reason} ({REQUIRE_POSTGIS_ENV} is set)", pytrace=False)
    pytest.skip(reason)


def _docker_unavailable_reason() -> str | None:
    try:
        import docker

        client = docker.from_env()
        try:
            client.ping()
        finally:
            client.close()
    except Exception as exc:  # any failure to reach the daemon means "no Docker"
        return (
            f"Docker is unavailable ({type(exc).__name__}: {exc}); start Docker or set "
            f"{TEST_DATABASE_URL_ENV} to a PostGIS server"
        )
    return None


def _wait_until_accepting(url: URL, timeout_s: float = _READY_TIMEOUT_S) -> None:
    """Retry a TCP connection from the host until the server answers ``SELECT 1``."""
    engine = create_db_engine(url, poolclass=pool.NullPool)
    deadline = time.monotonic() + timeout_s
    try:
        while True:
            try:
                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                return
            except OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def postgis_server_url() -> Iterator[URL]:
    """URL of a PostGIS server where the user may create databases."""
    external = os.environ.get(TEST_DATABASE_URL_ENV)
    if external:
        yield database_url(external)
        return

    reason = _docker_unavailable_reason()
    if reason is not None:
        _unavailable(reason)

    from testcontainers.community.postgres import PostgresContainer

    container = PostgresContainer(
        os.environ.get(POSTGIS_IMAGE_ENV, DEFAULT_POSTGIS_IMAGE),
        username=_CONTAINER_USER,
        password=secrets.token_hex(16),
        dbname=_CONTAINER_DB,
        driver=None,
    )
    with container:
        url = database_url(container.get_connection_url())
        _wait_until_accepting(url)
        yield url


@pytest.fixture(scope="session")
def postgis_url(postgis_server_url: URL) -> Iterator[URL]:
    """A throw-away database on the server, upgraded to Alembic head once per session."""
    name = f"{TEST_DATABASE_PREFIX}{uuid.uuid4().hex[:12]}"
    admin = create_db_engine(postgis_server_url, isolation_level="AUTOCOMMIT", poolclass=pool.NullPool)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = postgis_server_url.set(database=name)
    try:
        config = alembic_config(url)
        # Keep pytest's logging setup; alembic.ini would otherwise reconfigure the root logger.
        config.attributes["configure_logging"] = False
        command.upgrade(config, "head")
        yield url
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="session")
def postgis_engine(postgis_url: URL) -> Iterator[Engine]:
    engine = create_db_engine(postgis_url)
    yield engine
    engine.dispose()


@pytest.fixture
def db_connection(postgis_engine: Engine) -> Iterator[Connection]:
    """A connection whose transaction is rolled back after the test."""
    with rollback_connection(postgis_engine) as connection:
        yield connection


@pytest.fixture
def db_session(db_connection: Connection) -> Iterator[Session]:
    """An ORM session on ``db_connection``; its commits are rolled back after the test."""
    with rollback_session(db_connection) as session:
        yield session
