# roadfix-db

Single owner of the RoadFix SA database schema (PostgreSQL 16 + PostGIS 3). Every table change is an Alembic revision in `migrations/versions`; services never migrate tables themselves.

The database URL is never stored in `alembic.ini`. `migrations/env.py` takes it from, in order: a connection or URL passed to `roadfix_db.upgrade()` / `alembic_config()`, `alembic -x url=...`, then `ROADFIX_DATABASE_URL`.

```sh
# From the repository root
ROADFIX_DATABASE_URL=postgresql://user:pass@host/roadfix uv run alembic -c db/alembic.ini upgrade head
uv run alembic -c db/alembic.ini upgrade head --sql          # print the DDL, no database needed
uv run alembic -c db/alembic.ini revision --rev-id 0002 -m "add work_order"
```

```python
from roadfix_db import upgrade

upgrade("postgresql://user:pass@host/roadfix")   # or upgrade(connection=conn) inside a caller's transaction
```

Tests: `uv run pytest db`. The PostGIS tests take their server from the shared `postgis_server_url` fixture (`roadfix_testing.postgis`): a Testcontainers PostGIS container, or the server in `ROADFIX_TEST_DATABASE_URL`. They migrate a throw-away database, downgrade and re-upgrade it, and drop it afterwards; without Docker or that variable they are skipped.
