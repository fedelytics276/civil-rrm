"""Self-tests for the shared PostGIS fixtures in ``roadfix_testing.postgis``.

They run against a real PostgreSQL 16 + PostGIS 3 server: the Testcontainers container, or
the server named by ``ROADFIX_TEST_DATABASE_URL``. They are skipped when neither is available.
"""

from __future__ import annotations

import pytest
from alembic.script import ScriptDirectory
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import URL, Connection, Engine, pool, text
from sqlalchemy.orm import Session

from roadfix_common.db import create_db_engine
from roadfix_db import alembic_config
from roadfix_testing.postgis import (
    REQUIRE_POSTGIS_ENV,
    TEST_DATABASE_PREFIX,
    TEST_DATABASE_URL_ENV,
    rollback_savepoint,
    rollback_session,
)

_INSERT_AUTHORITY = text("INSERT INTO authority (id, name, authority_type) VALUES (:id, :id, 'SANRAL')")
_COUNT_AUTHORITIES = text("SELECT count(*) FROM authority")

authority_ids = st.sets(st.text(alphabet="abcdefghij", min_size=1, max_size=8), min_size=1, max_size=5)


def test_database_is_fresh_postgis_16_at_alembic_head(db_connection: Connection) -> None:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    assert db_connection.scalar(text("SELECT version_num FROM alembic_version")) == head
    assert db_connection.scalar(text("SELECT current_database()")).startswith(TEST_DATABASE_PREFIX)
    assert db_connection.scalar(text("SHOW server_version_num")).startswith("16")
    assert db_connection.scalar(text("SELECT postgis_lib_version()")).startswith("3.")
    assert db_connection.scalar(text("SHOW timezone")) == "Africa/Johannesburg"
    assert db_connection.scalar(_COUNT_AUTHORITIES) == 0


def test_db_session_commit_stays_inside_the_test_transaction(db_session: Session, postgis_engine: Engine) -> None:
    db_session.execute(_INSERT_AUTHORITY, {"id": "committed"})
    db_session.commit()
    assert db_session.scalar(_COUNT_AUTHORITIES) == 1
    with postgis_engine.connect() as other:
        assert other.scalar(_COUNT_AUTHORITIES) == 0


@given(ids=authority_ids)
def test_rollback_session_isolates_hypothesis_examples(postgis_engine: Engine, ids: set[str]) -> None:
    """Feature: national-pothole-management, shared-fixture self-test (no design property).

    Each example inserts and commits its own rows; a later example sees none of them.
    """
    with rollback_session(postgis_engine) as session:
        assert session.scalar(_COUNT_AUTHORITIES) == 0
        session.execute(_INSERT_AUTHORITY, [{"id": i} for i in ids])
        session.commit()
        assert session.scalar(_COUNT_AUTHORITIES) == len(ids)


@pytest.fixture
def setup_row(db_connection: Connection) -> Connection:
    db_connection.execute(_INSERT_AUTHORITY, {"id": "per-test-setup"})
    return db_connection


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(ids=authority_ids)
def test_rollback_savepoint_isolates_examples_sharing_test_setup(setup_row: Connection, ids: set[str]) -> None:
    """Examples share the per-test row but not each other's rows."""
    with rollback_savepoint(setup_row) as connection:
        assert connection.scalars(text("SELECT id FROM authority")).all() == ["per-test-setup"]
        connection.execute(_INSERT_AUTHORITY, [{"id": i} for i in ids])
        assert connection.scalar(_COUNT_AUTHORITIES) == 1 + len(ids)


def test_rollback_savepoint_recovers_after_a_database_error(db_connection: Connection) -> None:
    with rollback_savepoint(db_connection):
        db_connection.execute(_INSERT_AUTHORITY, {"id": "dup"})
        with pytest.raises(Exception, match="pk_authority"):
            db_connection.execute(_INSERT_AUTHORITY, {"id": "dup"})
    assert db_connection.scalar(_COUNT_AUTHORITIES) == 0


_INNER_CONFTEST = 'pytest_plugins = ["roadfix_testing.postgis"]\n'


def _database_names(server_url: URL) -> set[str]:
    engine = create_db_engine(server_url, poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            return set(connection.scalars(text("SELECT datname FROM pg_database")))
    finally:
        engine.dispose()


def test_external_server_is_reused_and_each_test_is_rolled_back(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, postgis_server_url: URL
) -> None:
    monkeypatch.setenv(TEST_DATABASE_URL_ENV, postgis_server_url.render_as_string(hide_password=False))
    pytester.makeconftest(_INNER_CONFTEST)
    pytester.makepyfile(
        """
        from sqlalchemy import text

        def test_a_commits_a_row(db_session):
            db_session.execute(text("INSERT INTO authority (id, name, authority_type) VALUES ('x', 'x', 'SANRAL')"))
            db_session.commit()

        def test_b_sees_no_row(db_connection):
            assert db_connection.scalar(text("SELECT count(*) FROM authority")) == 0
        """
    )
    before = _database_names(postgis_server_url)
    pytester.runpytest().assert_outcomes(passed=2)
    # The inner session's throw-away database was dropped when it ended.
    assert _database_names(postgis_server_url) == before


def _without_docker(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TEST_DATABASE_URL_ENV, raising=False)
    monkeypatch.setenv("DOCKER_HOST", f"unix://{pytester.path}/no-docker.sock")
    pytester.makeconftest(_INNER_CONFTEST)
    pytester.makepyfile("def test_needs_db(db_connection):\n    pass\n")


def test_skips_with_reason_when_docker_is_unavailable(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _without_docker(pytester, monkeypatch)
    monkeypatch.delenv(REQUIRE_POSTGIS_ENV, raising=False)
    result = pytester.runpytest("-rs")
    result.assert_outcomes(skipped=1)
    result.stdout.fnmatch_lines([f"*Docker is unavailable*{TEST_DATABASE_URL_ENV}*"])


def test_errors_when_docker_is_unavailable_but_postgis_is_required(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _without_docker(pytester, monkeypatch)
    monkeypatch.setenv(REQUIRE_POSTGIS_ENV, "1")
    result = pytester.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([f"*Docker is unavailable*{REQUIRE_POSTGIS_ENV} is set*"])
