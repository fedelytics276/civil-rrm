# RoadFix SA

National pothole management platform monorepo. TypeScript for every app and portal, Python 3.12 for every backend, data and AI service and the Edge_Kit, PostgreSQL 16 + PostGIS 3 as the database.

## Layout

| Path | Contents |
|---|---|
| `apps/` | TypeScript apps (React Native reporter and Field_App, Next.js lite web, portal, Public_Map) |
| `packages/api-client` | Typed client generated from the services' OpenAPI documents |
| `packages/schemas` | JSON Schemas for events and the canonical Signal record |
| `packages/ui` | Shared React components and MapLibre wrappers |
| `packages/config` | Shared `tsconfig` (strict), ESLint and Vitest presets |
| `services/` | Python services, one `pyproject.toml` each; `services/common` is the shared library |
| `edge/edge-kit` | Python Edge_Kit on-device software |
| `db/migrations`, `db/seed` | Alembic migrations (single schema owner) and reference-data loaders |
| `testing/` | `roadfix-testing`: shared pytest fixtures (disposable PostGIS database) |
| `infra/` | Infrastructure as code and data-residency policy checks |
| `tests/e2e` | Playwright + axe end-to-end and accessibility suites |

## TypeScript (pnpm + Turborepo)

```sh
pnpm install
pnpm build        # turbo run build
pnpm lint         # turbo run lint
pnpm typecheck    # turbo run typecheck
pnpm test         # turbo run test (Vitest)
```

Each package extends `@roadfix/config/tsconfig/*.json`, builds its ESLint config with `createConfig` from `@roadfix/config/eslint`, and merges `@roadfix/config/vitest` into its `vitest.config.ts`. The Vitest preset sets fast-check's global `numRuns` to 100.

### Generated API client

`packages/api-client` holds the OpenAPI document of every FastAPI service (`openapi/*.json`, exported by `scripts/openapi/export_openapi.py`) and the openapi-typescript types generated from them (`src/generated`). Both are committed. After changing a service API:

```sh
pnpm api-client:generate   # export OpenAPI, regenerate src/generated
pnpm api-client:check      # what CI runs: regenerate and fail if the result differs from git
```

Responses enter the front ends only through `validated(...)` with a Zod schema from `src/schemas.ts`; each schema is checked against the generated type with `satisfies`, so API drift fails `tsc`.

### Portal

`apps/portal` is the Next.js App Router portal. Copy `apps/portal/.env.example` to `.env.local` and point it at Keycloak and the platform (common) service. Sign-in uses the OIDC authorization code flow with PKCE; the portal admits a user only if the ID token proves MFA (`acr`/`amr`, same settings as the services) and `GET /auth/me` returns a portal role. Route groups `(campaign)`, `(authority)` and `(operations)` gate navigation by role; the services still authorise every API call.

## Python (uv)

```sh
uv sync                                    # Python 3.12 venv with every workspace member + dev tools
uv run pytest                              # all services
uv run pytest services/common              # one service
uv run pytest -m property                  # property-based tests only
```

The root `conftest.py` registers and loads the Hypothesis `ci` profile (`max_examples=100`; override with `HYPOTHESIS_PROFILE`) and the `@pytest.mark.property(number)` marker. Add a new service by creating `services/<name>/pyproject.toml`; the uv workspace picks up every `services/*` and `edge/*` member.

Tests that need the database request the fixtures from `roadfix_testing.postgis`, loaded by the root `conftest.py`: `db_connection` and `db_session` (rolled back after each test) and the session-scoped `postgis_engine`. The first such test starts a `postgis/postgis:16-3.4` container through Testcontainers, creates a throw-away database and upgrades it to Alembic head; the container is removed when the session ends. Set `ROADFIX_TEST_DATABASE_URL` to use an existing server instead. Without Docker or that variable the database tests are skipped; set `ROADFIX_TEST_REQUIRE_POSTGIS=1` in CI to make that an error. Hypothesis does not reset function-scoped fixtures between examples, so database property tests open their transaction per example:

```python
from roadfix_testing import rollback_session

@given(...)
def test_something(postgis_engine, ...):
    with rollback_session(postgis_engine) as session:   # rolled back after every example
        ...
```

Property tests follow the design's tagging convention:

```python
@pytest.mark.property(2)
@settings(max_examples=100)
@given(signal=signal_records())
def test_canonical_signal_round_trip(signal):
    """Feature: national-pothole-management, Property 2: ..."""
```
