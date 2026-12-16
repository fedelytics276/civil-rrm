# Implementation Plan: National Pothole Management Platform (RoadFix SA)

## Overview

This plan builds RoadFix SA incrementally in the monorepo layout from the design (`apps/`, `packages/`, `services/`, `edge/`, `db/`, `infra/`, `tests/`). TypeScript is used for every app and portal (Next.js, Next.js PWA, React Native Expo, MapLibre, generated OpenAPI client). Python is used for every backend, data and AI service and for the Edge_Kit (FastAPI, Pydantic v2, SQLAlchemy 2.x + GeoAlchemy2, Alembic, Shapely/pyproj, confluent-kafka, Celery Beat, PyTorch/ONNX, MLflow). PostgreSQL 16 + PostGIS 3 is the database.

The order makes the core Incident register and the national Campaign drill-down (National → Province → Municipality → Urban/Rural) usable early:

1. Foundations: scaffolding, shared domain models, Alembic baseline, Audit_Log, Geographic_Hierarchy and GeoJSON exchange, IAM/RBAC and per-Authority configuration.
2. Manual reporting pillar: Reporting_Service, Dedup_Service, triage, Routing_Engine, SLA escalation, Risk_Engine, Work_Orders, QA, Finance.
3. Campaign: Campaign_Manager, dashboard aggregation worker, metrics API, then the TypeScript Campaign_Dashboard, Authority_Dashboard and role portals.
4. Public outputs and channels: Public_Map, Notification_Service, reporter apps and Field_App.
5. Remote detection pillar: Ingestion_Gateway and Event_Bus, Signal parsing, Fusion_Engine and remote verification queue, MLOps, Edge_Kit, drone Flight_Requests, Waze two-way CIFS, detection coverage metrics, imagery privacy and DPIA.
6. Final wiring and end-to-end tests.

Every property test is a single Hypothesis (Python, `@settings(max_examples=100)`) or fast-check (TypeScript, `numRuns: 100`) test, tagged `Feature: national-pothole-management, Property {n}: {text}`, and placed in its own test file inside the owning service's `tests/` folder.

## Tasks

- [x] 1. Set up monorepo, shared domain model and database baseline
  - [x] 1.1 Scaffold the monorepo and tooling
    - Create `roadfix-sa/` layout: `apps/`, `packages/{api-client,schemas,ui,config}`, `services/common`, `edge/edge-kit`, `db/{migrations,seed}`, `infra/`, `tests/e2e`
    - Configure pnpm workspaces + Turborepo, TypeScript strict `tsconfig`, ESLint and Vitest presets in `packages/config`
    - Configure uv with one `pyproject.toml` per Python service; add pytest, Hypothesis (shared `ci` profile with `max_examples=100` in a root `conftest.py`) and a `property(number)` pytest marker
    - _Requirements: 17.5, 19.2_
  - [x] 1.2 Implement shared domain models in `services/common`
    - Pydantic v2 enums and models: Severity, Incident status, Candidate_Incident state, Municipality_Type, Settlement_Area, roles, Signal_Source type and status, Flight_Request status, rejection reasons
    - SAST clock abstraction (injectable clock) and South African working-day calendar with public holidays
    - SQLAlchemy 2.x session factory and GeoAlchemy2 base
    - _Requirements: 1.2, 5.5, 5.6, 6.10, 8.1, 11.6, 24.9_
  - [x] 1.3 Create the Alembic baseline migration in `db/migrations`
    - Tables: geographic_unit (adjacency + boundary geometry + urban boundary), geographic_closure, authority, road_segment, incident, report, audit_log, authority_config, user/role bindings, contractor/accreditation
    - Constraints for one owner per Road_Segment and one Municipality_Type per Municipality; spatial GiST indexes
    - _Requirements: 1.1, 1.2, 1.3, 6.1, 16.4_
  - [x] 1.4 Add a Testcontainers PostgreSQL + PostGIS pytest fixture
    - Disposable container, Alembic upgrade on start, per-example transaction rollback for Hypothesis tests
    - _Requirements: 1.4, 6.2_

- [x] 2. Implement the Audit_Log
  - [x] 2.1 Implement the hash-chained, append-only Audit_Log library in `services/common/audit`
    - Entry fields: actor, action type, record id, previous value, new value, SAST timestamp to the second; `entry_hash = SHA-256(prev_hash || canonical(row))`
    - Write-before-confirm helper that runs the domain change and the audit entry in one transaction and rejects the action if the entry cannot be written
    - Database trigger that blocks UPDATE/DELETE and blocks removal of entries younger than 5 years; rejected mutation attempts are recorded as new entries
    - Integrity check function and `GET /audit/integrity` endpoint returning intact flag, entries checked, and first broken entry id and timestamp
    - _Requirements: 16.1, 16.2, 16.3, 16.4, 16.6, 16.7_
  - [ ]* 2.2 Write property test for audit hash-chain tamper detection
    - **Property 22: Audit hash-chain tamper detection**
    - **Validates: Requirements 16.2, 16.3**
  - [ ]* 2.3 Write property test for write-before-confirm atomicity
    - **Property 23: Write-before-confirm atomicity**
    - **Validates: Requirements 16.1, 16.6**
  - [ ]* 2.4 Write unit tests for Audit_Log mutation and Auditor write rejection
    - Test that update/delete attempts by any actor are rejected and logged; test 5-year retention guard
    - _Requirements: 16.4, 16.7, 16.8_

- [x] 3. Implement Geographic_Hierarchy and GeoJSON exchange
  - [x] 3.1 Implement Geographic_Hierarchy model and load validation in `services/geo-io`
    - Enforce 1 national node, 9 Provinces, each Municipality under one Province, each Local under one District in the same Province, one Urban and one Rural node per Metro and Local
    - Reject a whole boundary load that breaks these rules, listing each failing Geographic_Unit id; maintain the closure table on load
    - Seed loader in `db/seed` for national and Province nodes
    - _Requirements: 1.1, 1.2, 1.3, 1.9_
  - [x] 3.2 Implement Geo_Parser and Geo_Printer
    - Parse RFC 7946 WGS84 GeoJSON: LineString/MultiLineString → Road_Segment, Polygon/MultiPolygon → Geographic_Unit boundary
    - Pre-parse limits (200 MB, 500,000 features); validation of geometry type, coordinate range, required properties, unknown Authority/parent, duplicate ids; error list of first 1,000 failures plus total count
    - Printer for nation, Geographic_Unit or Authority export with ids, owning Authority and parent
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.6_
  - [x] 3.3 Implement import apply for Road_Ownership_Map and boundaries
    - `POST /geo/import` and `GET /geo/export`; transactional apply that leaves all records unchanged on rejection
    - Single-owner invariant check on every Road_Ownership_Map change; Audit_Log entry per changed Road_Segment; added/changed/unchanged counts
    - _Requirements: 6.1, 7.5, 7.8, 7.9_
  - [x] 3.4 Implement the Incident geographic assignment job
    - Celery task run within 60 s of Incident creation using `ST_Contains` on Municipality and urban boundaries; exactly one match assigns Province, Metro/Local Municipality and Urban/Rural; otherwise flag "unlocated" and enqueue to the War_Room triage queue
    - War_Room manual assignment endpoint with audit; re-assignment of open Incidents within 24 h after a boundary load, auditing each change and leaving closed Incidents unchanged
    - _Requirements: 1.4, 1.5, 1.7, 1.8_
  - [ ]* 3.5 Write property test for GeoJSON round-trip
    - **Property 1: GeoJSON round-trip**
    - **Validates: Requirements 7.7**
  - [ ]* 3.6 Write property test for rejected import leaving state unchanged
    - **Property 4: Rejected import leaves state unchanged**
    - **Validates: Requirements 7.2, 7.3, 7.4, 7.5**
  - [ ]* 3.7 Write property test for geographic assignment by containment
    - **Property 9: Geographic assignment matches containment**
    - **Validates: Requirements 1.4, 1.5**
  - [ ]* 3.8 Write property test for the Road_Ownership_Map single-owner invariant
    - **Property 11: Road_Ownership_Map single-owner invariant**
    - **Validates: Requirements 6.1**
  - [ ]* 3.9 Write unit tests for hierarchy load validation
    - Test missing parent Province, Local without District, Metro without Urban/Rural nodes
    - _Requirements: 1.1, 1.3, 1.9_

- [x] 4. Implement IAM/RBAC and per-Authority configuration
  - [x] 4.1 Implement IAM enforcement in `services/common/auth`
    - OIDC token validation (Keycloak) as FastAPI dependencies; 11 roles with permission sets including Drone_Operator, Information_Officer and Model_Reviewer
    - Authority scoping for Triage_Officer and Roads_Manager; War_Room read across Authorities; Auditor read-only
    - MFA required for all non-public roles; 15-minute lockout after 5 failed attempts; role/Authority changes enforced within 5 minutes; denied attempts audited with no content returned
    - _Requirements: 15.5, 16.5, 16.8, 17.1, 17.2, 17.3, 17.4, 17.7, 17.8, 17.9, 28.1_
  - [x] 4.2 Implement the per-Authority configuration service in `services/common/config`
    - Values: acknowledgement SLA, repair SLA per Severity, merge distance, inspection sample rate, Warranty_Period, risk weights and proximity distance, Signal_Source rate limits, review/auto-verify thresholds, waiting and expiry periods, detection gap fraction, Raw_Imagery retention period
    - Whole-change range validation with named fields; defaults; audit of previous/new values; effective within 5 minutes; snapshot of config onto each Incident and Work_Order at creation
    - Missing acknowledgement SLA or Low repair SLA flags the Authority as routing-blocked
    - _Requirements: 8.8, 9.2, 9.9, 18.1, 18.2, 18.3, 18.4, 18.5, 18.6, 18.7, 20.14, 24.15, 24.16, 27.13, 28.10_
  - [ ]* 4.3 Write property test for role and Authority scope enforcement
    - **Property 24: Role and Authority scope enforcement**
    - **Validates: Requirements 15.5, 17.1, 17.2, 17.7**
  - [ ]* 4.4 Write property test for configuration validation, defaults and snapshotting
    - **Property 44: Configuration range validation, defaults and snapshotting**
    - **Validates: Requirements 18.3, 18.5, 18.6, 18.7**
  - [ ]* 4.5 Write unit tests for MFA lockout and permission-change propagation
    - _Requirements: 17.4, 17.8, 17.9_

- [x] 5. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 6. Implement reporting, de-duplication and triage
  - [x] 6.1 Implement the Reporting_Service in `services/reporting`
    - `POST /reports`, `POST /reports/batch` (ordered offline flush), `GET /reports/{ref}`; validation of GPS, 1–5 in-app photos with embedded GPS and timestamp, description ≤500 chars; per-field errors
    - USSD, WhatsApp and call-centre adapters that require a location and return the reference through the same channel; channel recorded on each Report; anonymous and registered reporters
    - Durable intake queue that confirms receipt before passing Reports to the Dedup_Service (tiered hand-off times)
    - _Requirements: 4.1, 4.2, 4.3, 4.5, 4.6, 4.7, 4.10, 4.11, 4.14, 19.3, 19.4, 19.5_
  - [x] 6.2 Implement the Dedup_Service in `services/dedup`
    - Merge Report into the nearest open Incident within the Authority merge distance (location = first Report GPS), else create Incident with status "received"; link reporters; audit the merge
    - Linked-Report count kept equal to merged Reports; trigger the geographic assignment job on Incident creation
    - _Requirements: 5.1, 5.2, 5.3, 5.4_
  - [x] 6.3 Implement triage verify, reject and merge in `services/dedup/triage.py`
    - `POST /incidents/{id}/verify` (Severity required), reject with allowed reasons, Triage_Officer merge with surviving Incident; errors for missing/invalid values; audit entries; emit status-change events
    - _Requirements: 5.5, 5.6, 5.7, 5.8, 5.9_
  - [ ]* 6.4 Write property test for dedup nearest-merge
    - **Property 12: Dedup merges into the nearest open Incident or creates one**
    - **Validates: Requirements 5.1, 5.2**
  - [ ]* 6.5 Write property test for dedup idempotence
    - **Property 13: Dedup idempotence**
    - **Validates: Requirements 5.3**
  - [ ]* 6.6 Write property test for the linked-Report-count invariant
    - **Property 14: Linked-Report-count invariant**
    - **Validates: Requirements 5.4**
  - [ ]* 6.7 Write unit tests for Report validation and triage errors
    - Test >5 photos, missing photo GPS, missing channel location, invalid rejection reason, missing Severity
    - _Requirements: 4.3, 4.14, 5.8, 5.9_

- [x] 7. Implement routing, ownership disputes and SLA escalation
  - [x] 7.1 Implement the Routing_Engine in `services/routing`
    - On verification, within 5 minutes, assign to the owner of the nearest Road_Segment within 30 m (`ST_DWithin`/`ST_Distance` on geography); ties within 1 m between different owners flag "ambiguous ownership"; no segment flags "no road match"; routing-blocked Authorities go to the War_Room triage queue
    - War_Room manual assignment from the triage queue; auto-assignment rate report
    - _Requirements: 6.2, 6.3, 6.4, 6.5, 6.11, 18.7_
  - [x] 7.2 Implement ownership disputes in `services/routing/disputes.py`
    - Create dispute (proposed Authority, 1–500 char reason) with validation; War_Room notification within 15 minutes; resolve in favour of another Authority (reassign + Road_Ownership_Map update as separate audit entries) or confirm current
    - _Requirements: 6.6, 6.7, 6.8, 6.9_
  - [x] 7.3 Implement the Escalation_Service in `services/escalation`
    - Celery Beat timers with the injectable clock: three-tier acknowledgement escalation (Roads_Manager, head of department, War_Room escalation queue); SLA_Breach marking that persists after repair; reassignment restarts acknowledgement SLA and keeps repair SLA from verification
    - Dispute escalation to the War_Room head after 5 working days
    - _Requirements: 6.10, 8.1, 8.2, 8.3, 8.4, 8.5, 8.7_
  - [ ]* 7.4 Write property test for routing to the nearest owner within 30 m
    - **Property 10: Routing selects the nearest owning Authority within 30 m**
    - **Validates: Requirements 6.2, 6.3, 6.4**
  - [ ]* 7.5 Write property test for three-tier acknowledgement escalation
    - **Property 36: Three-tier acknowledgement escalation**
    - **Validates: Requirements 8.2, 8.3, 8.4**
  - [ ]* 7.6 Write property test for SLA_Breach marking and persistence
    - **Property 37: SLA_Breach marking and persistence**
    - **Validates: Requirements 8.5**
  - [ ]* 7.7 Write property test for reassignment SLA handling
    - **Property 38: Reassignment resets acknowledgement, preserves repair SLA**
    - **Validates: Requirements 8.7**
  - [ ]* 7.8 Write unit tests for disputes and working-day escalation
    - Test dispute validation errors, holiday-spanning 5 working days, default repair SLAs
    - _Requirements: 6.7, 6.10, 8.1_

- [x] 8. Implement risk-based prioritisation
  - [x] 8.1 Implement the Risk_Engine in `services/risk`
    - Integer Risk_Score 0–100 from Severity, traffic volume, road class, speed limit, proximity to schools/clinics/freight routes (configured distance), damage/accident Reports; Authority weights or Platform defaults
    - Recalculate within 15 minutes on input or weight change with audit; "partial" score with missing factors listed
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.7_
  - [x] 8.2 Implement the ranked list and work packages in `services/risk/planning.py`
    - Ranked open-Incident list (descending Risk_Score, ties by earliest report); work package creation of 2–200 Incidents within 50–5,000 m with per-Incident failure reasons
    - _Requirements: 9.5, 9.6, 9.8_
  - [ ]* 8.3 Write property test for Risk_Score bounds and Severity monotonicity
    - **Property 19: Risk_Score bounds and Severity monotonicity**
    - **Validates: Requirements 9.1, 9.3**
  - [ ]* 8.4 Write unit tests for work package validation
    - _Requirements: 9.6, 9.8_

- [x] 9. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 10. Implement Work_Orders, QA and Finance
  - [x] 10.1 Implement Work_Order creation in `services/work-orders`
    - `POST /work-orders` for 1–100 Incidents or a work package; accreditation check; eligibility check (own Authority, verified/assigned, not on another open Work_Order, not "auto-verified, awaiting confirmation"); set Incidents to "scheduled"; audit
    - _Requirements: 10.1, 10.2, 10.8, 24.11_
  - [x] 10.2 Implement repair records, closure and planned closures in `services/work-orders/close.py`
    - Field record sync endpoint (arrival time, approved repair method, materials, area 0.01–1,000.00 m², crew, Repair_Evidence)
    - `POST /work-orders/{id}/close`: before/after in-app photos, GPS ≤30 m, timestamp order, cost R0.00–R9,999,999.99; set Incidents "repaired"; cold-mix follow-up Incident; emit Work_Order-closed event
    - Planned closure recording with Road_Segment, start and end time validation
    - _Requirements: 10.3, 10.4, 10.5, 10.6, 10.7, 10.9, 10.11, 26.10_
  - [x] 10.3 Implement the QA_Service in `services/qa`
    - On Work_Order close: select all High/Critical and sample Low/Medium at the configured rate; close unselected Incidents and start Warranty_Period
    - Inspection pass/fail with failure photo, reopen at R0 to the original Contractor, independence check, inspection-overdue after 10 working days
    - Warranty rework linkage for new Incidents within merge distance (most recent qualifying repair); warranty failure rate report; drone repair-audit selection hook
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.5, 11.6, 11.7, 11.8_
  - [x] 10.4 Implement the Finance_Module in `services/finance`
    - Budget_Allocation per Authority and financial year (April or July start), Geographic_Unit splits within jurisdiction and total
    - Spend recorded on Work_Order close per Authority and Geographic_Unit; cost per repair and per m²; one-time 90% alert; "no budget recorded" flag
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.5, 12.6, 12.7, 12.8, 12.9_
  - [ ]* 10.5 Write property test for Work_Order transitions and eligibility
    - **Property 39: Work_Order status transitions and eligibility**
    - **Validates: Requirements 10.1, 10.7, 10.8, 24.11**
  - [ ]* 10.6 Write property test for repair evidence validation
    - **Property 40: Repair evidence validation**
    - **Validates: Requirements 10.4, 10.9**
  - [ ]* 10.7 Write statistical property test for inspection sampling
    - **Property 41: Inspection sampling statistics**
    - **Validates: Requirements 11.1**
  - [ ]* 10.8 Write property test for warranty rework linkage
    - **Property 42: Warranty rework linkage at R0**
    - **Validates: Requirements 11.7**
  - [ ]* 10.9 Write property test for Inspector independence
    - **Property 43: Inspector independence**
    - **Validates: Requirements 11.5**
  - [ ]* 10.10 Write property test for the Spend invariant
    - **Property 20: Spend invariant**
    - **Validates: Requirements 12.9, 12.4**
  - [ ]* 10.11 Write property test for the budget split constraint
    - **Property 21: Budget split constraint**
    - **Validates: Requirements 12.2, 12.3**
  - [ ]* 10.12 Write unit tests for cold-mix follow-up, 90% alert and no-budget flag
    - _Requirements: 10.6, 12.7, 12.8_

- [x] 11. Implement campaigns, dashboard aggregation and the metrics API
  - [x] 11.1 Implement the Campaign_Manager in `services/campaigns`
    - Campaign definition validation (name, dates, scope of nation/Provinces/Municipalities, targets in range) with per-field errors; "scheduled"/"active"/"closed" transitions via Celery Beat at SAST boundaries
    - Notify Roads_Managers of Authorities owning Road_Segments in scope; participation confirmation and rejection rules; Campaign Incident inclusion rule; freeze metrics at close
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 2.10_
  - [x] 11.2 Implement the dashboard aggregation worker in `services/dashboard-aggregation`
    - Kafka consumer of Incident-status-change, Work_Order-closed and budget events; Alembic migration for the aggregate table keyed by (campaign, Settlement_Area, metric), the filtered aggregate table (severity, status, source type, day), and the per-Incident fact table partitioned by campaign
    - Leaf facts at Settlement_Area level; unlocated bucket held outside the provincial tree; ≤15-minute freshness and last-updated timestamp; reconciliation Celery job alerting on mismatches
    - _Requirements: 1.6, 3.9, 3.14, 8.6_
  - [x] 11.3 Implement the metrics API `GET /campaigns/{id}/metrics`
    - Additive metrics summed via the closure table (Province = Metro + Local, District = its Locals, national = Provinces + unlocated); non-additive metrics recomputed from node facts; "no data" for zero divisors
    - Status counts, Severity mix with ungraded count, SLA compliance, budget/spend/cost per repair, targets with variance or "no target", backlog per 100 km map bands, filters, jurisdiction limits below Province, CSV export, SLA breach list
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.10, 3.11, 3.12, 3.15, 3.16, 8.6_
  - [ ]* 11.4 Write property test for the additive roll-up invariant
    - **Property 5: Roll-up invariant for additive metrics**
    - **Validates: Requirements 3.9, 27.7**
  - [ ]* 11.5 Write property test for recomputed non-additive metrics
    - **Property 6: Non-additive metrics are recomputed, not summed**
    - **Validates: Requirements 3.7, 3.8, 27.7**
  - [ ]* 11.6 Write property test for divisor-zero "no data"
    - **Property 7: Divisor-zero yields "no data"**
    - **Validates: Requirements 3.7, 3.8, 25.5, 27.1, 27.2, 27.4, 27.8**
  - [ ]* 11.7 Write property test for unlocated exclusion
    - **Property 8: Unlocated Incidents are excluded everywhere but the separate count**
    - **Validates: Requirements 1.6, 3.9**
  - [ ]* 11.8 Write unit tests for Campaign validation and status transitions
    - _Requirements: 2.4, 2.8, 2.9, 2.10_

- [ ] 12. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 13. Build the TypeScript portal: Campaign_Dashboard, Authority_Dashboard and role portals
  - [ ] 13.1 Generate the API client and set up the portal shell
    - CI script that exports OpenAPI from each FastAPI service and regenerates `packages/api-client` with openapi-typescript, failing on uncommitted drift; Zod validators at the client boundary
    - `packages/ui` MapLibre wrapper and shared components; `apps/portal` Next.js App Router shell with OIDC + MFA sign-in and role-based route groups
    - _Requirements: 17.1, 17.4_
  - [ ] 13.2 Implement the Campaign_Dashboard drill-down in `apps/portal/app/(campaign)`
    - Campaign selector and national view; drill-down Province → Metro/District groups (Locals under Districts) → Urban/Rural; breadcrumb to ancestors
    - Metric cards, status counts, Severity mix, targets/variance, MapLibre choropleth with ≥5 bands and "no data" colour, filters, jurisdiction message, CSV export, last-updated time, retry on retrieval error keeping the previous view
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.10, 3.11, 3.12, 3.14, 3.15, 3.16, 3.17_
  - [ ] 13.3 Implement the Authority_Dashboard in `apps/portal/app/(authority)`
    - Backend endpoint in `services/dashboard-aggregation` plus UI: open Incidents per Severity, median repair time, SLA compliance, budget/spend, Contractor table, Campaign targets and rank, SLA breach list, inspection-overdue flags, "no data" indicators, access denial for other Authorities
    - _Requirements: 8.6, 11.6, 15.1, 15.2, 15.3, 15.4, 15.5, 15.6_
  - [ ] 13.4 Implement War Room, triage and administrator portal pages in `apps/portal/app/(operations)`
    - War_Room triage queue (unlocated, ambiguous ownership, no road match, routing-blocked), escalation queue, dispute resolution, Campaign creation and participation
    - Triage_Officer verify/reject/merge; Roads_Manager ranked list, work packages, Work_Orders and budgets; Platform_Administrator configuration, users/roles, GeoJSON import/export
    - _Requirements: 1.7, 2.1, 2.6, 5.5, 5.6, 5.7, 6.5, 6.8, 6.9, 7.9, 9.5, 9.6, 10.1, 12.1, 18.1_
  - [ ]* 13.5 Write Vitest component tests for the Campaign_Dashboard
    - Test drill-down navigation, "no data"/"no target" rendering, filter display and error retry
    - _Requirements: 3.2, 3.8, 3.10, 3.12, 3.17_
  - [ ]* 13.6 Write Playwright end-to-end test for the national drill-down
    - Seeded PostGIS: National → Province → Municipality → Urban/Rural with roll-up totals checked
    - _Requirements: 3.1, 3.2, 3.4, 3.9_

- [ ] 14. Implement the Public_Map and the Notification_Service
  - [ ] 14.1 Implement the public read API in `services/dashboard-aggregation/public.py`
    - Open (verified/assigned/scheduled) and repaired-in-12-months Incidents; exclude received, rejected and unlocated; strip reporter data, channel and unconfirmed photos; per-Authority and per-Geographic_Unit backlog, median repair time and SLA compliance; ≤15-minute freshness
    - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5, 14.7, 28.9_
  - [ ] 14.2 Implement the Public_Map app in `apps/public-map`
    - Server-rendered Next.js with MapLibre vector tiles (Martin), list view, Incident detail and Authority performance pages; no sign-in; WCAG 2.1 AA markup and keyboard navigation
    - _Requirements: 14.1, 14.3, 14.6, 14.8_
  - [ ] 14.3 Implement the Notification_Service in `services/notifications`
    - Consume status-change events; one message per registered reporter per change through the channel of their most recent linked Report; rejection reason messages; Celery retry up to 3 times within 60 minutes with outcome recorded; recipient-only data
    - _Requirements: 5.5, 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7_
  - [ ]* 14.4 Write property test for Public_Map inclusion and anonymisation
    - **Property 27: Public_Map inclusion and anonymisation**
    - **Validates: Requirements 14.1, 14.2, 14.4, 14.5**
  - [ ]* 14.5 Write property test for reporter data isolation in notifications
    - **Property 25: Reporter data isolation in notifications**
    - **Validates: Requirements 13.7**
  - [ ]* 14.6 Write property test for one notification per reporter per change
    - **Property 26: Exactly one notification per reporter per status change**
    - **Validates: Requirements 13.1, 13.4, 13.5**
  - [ ]* 14.7 Write axe-core accessibility tests for every Public_Map page
    - `@axe-core/playwright` scans of map, list, Incident detail and Authority performance pages, failing on WCAG 2.1 A/AA violations
    - _Requirements: 14.8_

- [ ] 15. Build the reporter apps and the Field_App
  - [ ] 15.1 Implement the shared offline queue and photo compression package `packages/offline`
    - Queue of up to 20 pending Reports with "pending upload" status, offline-limit message, ordered flush within 60 s of reconnect via `POST /reports/batch`
    - Client-side compression of a Report with photos to ≤500 KB
    - _Requirements: 4.4, 4.9, 4.12, 4.13_
  - [ ] 15.2 Implement the lite web app in `apps/lite-web`
    - Next.js PWA with service worker and IndexedDB queue backend; in-app camera capture with GPS and timestamp; per-field validation and reference number display
    - _Requirements: 4.1, 4.2, 4.3, 4.8, 4.10_
  - [ ] 15.3 Implement the reporter mobile app in `apps/reporter-mobile`
    - React Native (Expo) with SQLite queue backend, in-app camera, optional registration and status tracking
    - _Requirements: 4.1, 4.3, 4.6, 4.7, 4.10_
  - [ ] 15.4 Implement the Field_App in `apps/field-app`
    - React Native (Expo) offline store for arrival time, method, materials, area, crew and before/after evidence; sync within 5 minutes of reconnect; unsynchronised count and retry every ≤5 minutes; Inspector pass/fail capture
    - _Requirements: 10.3, 10.4, 10.10, 11.4_
  - [ ]* 15.5 Write fast-check property test for client offline queue ordering
    - Mirrors **Property 32: Ordered no-loss store-and-forward** (client queue)
    - **Validates: Requirements 4.4, 4.12, 4.13**
  - [ ]* 15.6 Write fast-check test for client compression to ≤500 KB
    - _Requirements: 4.9_

- [ ] 16. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 17. Implement signal ingestion and the Event_Bus
  - [ ] 17.1 Define Event_Bus topics and event schemas
    - JSON Schemas in `packages/schemas` for payload-accepted, Signal, Incident-status-change and Work_Order events, shared with Python via generated Pydantic models; Kafka topic config partitioned by Geographic_Unit
    - _Requirements: 20.1, 20.7_
  - [ ] 17.2 Implement the Ingestion_Gateway in `services/ingestion-gateway`
    - `POST /ingest` with mTLS/signed Partner_Credential validation, per-source rate limiting with retry interval, idempotent (source id, source event id) handling, ingestion id ack
    - Pseudonymisation of device/phone/account/driver/vehicle ids with a 24-hour rotating keyed pseudonym before storage or publish
    - Durable outbox retaining payloads during Event_Bus outages up to 24 h with in-order replay; reject with retry interval when capacity is exhausted; reject payloads from suspended sources
    - _Requirements: 20.1, 20.3, 20.4, 20.5, 20.6, 20.9, 20.10, 20.13, 28.7_
  - [ ] 17.3 Implement the Signal_Source registry and health monitor in `services/ingestion-gateway/sources.py`
    - Activation requiring an approved DPIA and Data_Sharing_Agreement details; suspension at agreement expiry with notifications; "degraded" mark after 60 silent minutes in active hours and clearing on recovery, with audit and notifications
    - _Requirements: 20.11, 20.12, 28.5, 28.6, 28.7, 28.12_
  - [ ]* 17.4 Write property test for ingestion idempotence
    - **Property 18: Ingestion idempotence**
    - **Validates: Requirements 20.6**
  - [ ]* 17.5 Write property test for pseudonymisation
    - **Property 28: Pseudonymisation of vibration and shock Signals**
    - **Validates: Requirements 20.9**
  - [ ]* 17.6 Write property test for ordered no-loss store-and-forward
    - **Property 32: Ordered no-loss store-and-forward**
    - **Validates: Requirements 20.10, 20.13, 22.5, 22.6**
  - [ ]* 17.7 Write property test for rate limiting
    - **Property 33: Rate-limit rejects only the excess**
    - **Validates: Requirements 20.5**
  - [ ]* 17.8 Write property test for the credential validation gate
    - **Property 34: Credential validation gate**
    - **Validates: Requirements 20.1, 20.4**

- [ ] 18. Implement Signal parsing and the canonical Signal format
  - [ ] 18.1 Implement the Signal_Parser in `services/signal-io`
    - Kafka consumer parsing Waze, telematics/vibration, Edge_Kit and drone payloads into canonical Signals; schema, field, range and timestamp validation; rejection records per source; pass Signals to the Fusion_Engine within 5 minutes
    - _Requirements: 20.7, 21.1, 21.2, 21.3, 21.4_
  - [ ] 18.2 Implement the Signal_Printer and export
    - Canonical Signal JSON (7-decimal WGS84, offset timestamps); `GET /signals/export` with request validation and zero-record files; rejection counts and recent rejections view per Signal_Source
    - _Requirements: 21.5, 21.6, 21.8, 21.9_
  - [ ]* 18.3 Write property test for canonical Signal round-trip
    - **Property 2: Canonical Signal round-trip**
    - **Validates: Requirements 21.7**
  - [ ]* 18.4 Write property test for Signal parse acceptance and rejection
    - **Property 35: Signal parse accepts valid and rejects invalid payloads**
    - **Validates: Requirements 21.1, 21.2, 21.3, 21.4**

- [ ] 19. Implement the Fusion_Engine and remote verification queue
  - [ ] 19.1 Implement Signal linking and confidence scoring in `services/fusion`
    - Link to nearest open Incident, else nearest open Candidate_Incident, else new Candidate_Incident, using the merge distance of the nearest Road_Segment owner (default 15 m), ties to earliest-created
    - Integer Confidence_Score from signal count, distinct source types, Detection confidence, age and source precision (monotone in new source types); suggested Severity or "not available"
    - _Requirements: 20.8, 24.1, 24.2, 24.3, 24.4, 24.5_
  - [ ] 19.2 Implement the remote verification queue and decisions in `services/fusion/queue.py`
    - Enqueue at review threshold to the owning Authority or War_Room "no road match"; confirm/reject with validation and state guards; auto-verification with "auto-verified, awaiting confirmation" mark and confirmation flow; expiry job; route created Incidents under Routing_Engine
    - _Requirements: 24.6, 24.8, 24.9, 24.10, 24.12, 24.14, 24.17, 24.18_
  - [ ] 19.3 Extend the Dedup_Service to convert Candidate_Incidents
    - Report within merge distance of a Candidate_Incident and no open Incident creates the Incident from the candidate, links Report and Signals, sets "converted"
    - _Requirements: 5.2, 24.13_
  - [ ]* 19.4 Write property test for single-link fusion precedence
    - **Property 15: Fusion links each Signal exactly once by precedence**
    - **Validates: Requirements 24.1, 24.2**
  - [ ]* 19.5 Write property test for fusion idempotence
    - **Property 16: Fusion idempotence**
    - **Validates: Requirements 24.3**
  - [ ]* 19.6 Write property test for Confidence_Score bounds and monotonicity
    - **Property 17: Confidence_Score bounds and monotonicity in new source types**
    - **Validates: Requirements 24.4, 24.5**
  - [ ]* 19.7 Write property test for candidate and auto-verify decisions
    - **Property 45: Candidate and auto-verify decision validity and state guards**
    - **Validates: Requirements 24.8, 24.9, 24.10, 24.12, 24.17, 24.18**
  - [ ]* 19.8 Write property test for Report conversion of a Candidate_Incident
    - **Property 46: Report converts a Candidate_Incident**
    - **Validates: Requirements 24.13, 5.2**
  - [ ] 19.9 Implement the remote verification queue UI in `apps/portal/app/(remote)`
    - Confidence_Score, suggested Severity, Signal counts per source type, model versions, Blurred_Imagery, area and depth; confirm/reject actions with error and state messages
    - _Requirements: 24.7, 24.8, 24.9, 24.12, 24.17, 24.18_

- [ ] 20. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 21. Implement the Model_Registry and MLOps
  - [ ] 21.1 Implement the Model_Registry in `services/mlops`
    - MLflow-backed entries with training data ref, precision/recall, Urban/Rural results, detection type, blurring result, status; approval gates with each failing condition listed; approval recording and audit
    - _Requirements: 22.4, 25.1, 25.3, 25.9_
  - [ ] 21.2 Implement decision recording, performance report and drift monitoring in `services/mlops/monitoring.py`
    - Record Triage_Officer decisions against each Detection and version; model performance report (precision, recall from Ground_Truth_Surveys, "no data"); daily drift alert with suppression until recovery; auto-verify precision guard that disables auto-verification per Authority
    - _Requirements: 25.2, 25.4, 25.5, 25.6, 25.7_
  - [ ] 21.3 Implement deploy, publish and rollback in `services/mlops/deploy.py`
    - Only approved versions deployable to drone processing or publishable to Edge_Kits; rollback to most recent earlier approved version of the same detection type, retiring the rolled-back version, or reject when none exists
    - _Requirements: 22.11, 25.8, 25.10, 25.11_
  - [ ] 21.4 Implement the Model_Reviewer portal pages in `apps/portal/app/(models)`
    - Registry list, approval with failing-condition display, performance report, drift alerts
    - _Requirements: 25.3, 25.5, 25.6, 28.1_
  - [ ]* 21.5 Write property test for model approval gates
    - **Property 47: Model approval gates**
    - **Validates: Requirements 22.4, 25.1, 25.3, 25.9**
  - [ ]* 21.6 Write property test for Detection version immutability
    - **Property 48: Detection version immutability**
    - **Validates: Requirements 25.2**
  - [ ]* 21.7 Write property test for rollback selection
    - **Property 49: Rollback selects the most recent earlier approved version**
    - **Validates: Requirements 25.8, 25.11**
  - [ ]* 21.8 Write statistical tests for drift alerts and the auto-verify disable trigger
    - Test minimum sample sizes (100 Detections, 50 Incidents) and alert suppression
    - _Requirements: 25.6, 25.7_

- [ ] 22. Implement the Edge_Kit on-device software
  - [ ] 22.1 Implement the capture, detection and blurring pipeline in `edge/edge-kit`
    - ONNX Runtime inference above 5 km/h; detection message with GPS, timestamp, model version, confidence, area; OpenCV face and plate blurring before storage; deletion of unblurred and non-detection frames within 60 s; discard images whose blurring fails and count them
    - _Requirements: 22.1, 22.2, 22.3, 22.10_
  - [ ] 22.2 Implement store-and-forward upload in `edge/edge-kit/uplink.py`
    - SQLite queue for ≥72 h of driving, oldest-first upload within 15 minutes of reconnect, evict oldest when full and report counts; mTLS upload with the device certificate
    - _Requirements: 22.5, 22.6, 22.7_
  - [ ] 22.3 Implement model installation and the Edge_Kit registry
    - Edge_Kit installs approved published versions within 24 h of next connection, keeps the previous version and reports failures; Platform registry of device id, host vehicle, organisation, versions, last upload; administrator notification on install failure
    - _Requirements: 22.8, 22.9, 22.12_
  - [ ]* 22.4 Write property test for blurred-only uploads
    - **Property 31: Edge_Kit uploads only blurred imagery**
    - **Validates: Requirements 22.2, 22.3, 22.10**
  - [ ]* 22.5 Write unit tests for Edge_Kit store-and-forward and install fallback
    - Test oldest-first upload, eviction counts and failed-install fallback
    - _Requirements: 22.5, 22.6, 22.12_

- [ ] 23. Implement drone survey operations
  - [ ] 23.1 Implement Flight_Request triggers in `services/flight-requests`
    - Scheduled survey dates, SAWS warning intake mapped to Geographic_Units for post-storm requests, low-confidence rural candidates after the waiting period, and repair-audit requests from the QA_Service
    - _Requirements: 11.1, 23.1, 23.2, 23.3, 23.4_
  - [ ] 23.2 Implement approval, offers and assignment in `services/flight-requests/dispatch.py`
    - Approval by owning Roads_Manager or War_Room; offer to operators with valid SACAA documents on the planned date; assignment document check; VLOS-only flight plans; "no operator available" after 48 h
    - _Requirements: 23.5, 23.6, 23.7, 23.12_
  - [ ] 23.3 Implement imagery upload, processing and completion in `services/flight-requests/imagery.py`
    - Upload validation (assigned operator, embedded GPS and timestamp); blurring within 24 h; detection with the approved model within 48 h and Signals to the Fusion_Engine; completion with cost into Detection_Cost; overdue marking
    - _Requirements: 23.8, 23.9, 23.10, 23.11, 23.13, 23.14_
  - [ ] 23.4 Implement the Drone_Operator portal pages in `apps/portal/app/(drone)`
    - Offered and assigned Flight_Requests, acceptance, flight plan submission, imagery upload with per-image rejection reasons, completion form
    - _Requirements: 23.5, 23.7, 23.13, 23.14, 28.1_
  - [ ]* 23.5 Write unit tests for Flight_Request triggers, documents and overdue handling
    - Test BVLOS rejection, expired licence rejection, post-storm 48 h window, duplicate low-confidence suppression
    - _Requirements: 23.2, 23.3, 23.6, 23.7, 23.11_

- [ ] 24. Implement the two-way Waze_Connector
  - [ ] 24.1 Implement the CIFS formatter and parser in `services/waze-connector/cifs.py`
    - lxml-based CIFS hazard and closure records with exclusion of reporter data, photos, Signal_Source ids and Contractor names
    - _Requirements: 26.4, 26.6, 28.9_
  - [ ] 24.2 Implement Waze alert retrieval in `services/waze-connector/pull.py`
    - Celery Beat poll at ≤5-minute intervals, skip seen Waze alert ids, submit to the Ingestion_Gateway; degraded after 3 consecutive failures and clearing on success
    - _Requirements: 20.2, 20.11, 20.12_
  - [ ] 24.3 Implement hazard and closure publishing in `services/waze-connector/publish.py`
    - Publish on verification or reopen, update on Severity change, remove on repaired/rejected; closures published and removed at end time or Work_Order closure; retry every ≤5 minutes for 2 h then notify; record publish and removal times
    - _Requirements: 10.11, 26.1, 26.2, 26.3, 26.7, 26.8, 26.9_
  - [ ]* 24.4 Write property test for CIFS round-trip
    - **Property 3: CIFS round-trip**
    - **Validates: Requirements 26.5**
  - [ ]* 24.5 Write property test for Waze output anonymisation
    - **Property 29: Waze output anonymisation**
    - **Validates: Requirements 26.6**
  - [ ]* 24.6 Write property test for hazard lifecycle
    - **Property 50: At most one hazard per Incident with correct lifecycle**
    - **Validates: Requirements 26.1, 26.2, 26.9**

- [ ] 25. Implement detection coverage metrics
  - [ ] 25.1 Implement Detection_Cost recording in `services/finance/detection_cost.py`
    - Entry by Platform_Administrator or own-Authority Roads_Manager for non-drone types, replacement with previous/new audit, validation and rejected-attempt audit
    - _Requirements: 27.6, 27.12_
  - [ ] 25.2 Extend the aggregation worker and metrics API with Detection_Coverage_Metrics
    - Remotely detected count and share, median Signal-to-verification time, first-source counts summing to verified Incidents, apportioned cost per verified Incident, no-field-visit confirmations, Urban/Rural density per 100 km, Signal_Source type filter, CSV export columns
    - _Requirements: 27.1, 27.2, 27.3, 27.4, 27.5, 27.7, 27.8, 27.10, 27.11_
  - [ ] 25.3 Implement the detection gap flag in `services/dashboard-aggregation/detection_gap.py`
    - Daily job flags "possible detection gap" for active Campaigns, sends one proposed "scheduled" Flight_Request per Authority per Campaign for its Rural paved Road_Segments, and clears the flag when the condition ends
    - _Requirements: 27.9, 27.14_
  - [ ] 25.4 Add Detection_Coverage_Metrics panels to the Campaign_Dashboard
    - Coverage panels, Signal_Source filter, detection gap badge and Urban/Rural density in `apps/portal/app/(campaign)`
    - _Requirements: 27.1, 27.8, 27.9, 27.10_
  - [ ]* 25.5 Write unit tests for coverage metrics and cost apportionment
    - Test first-source counts summing, apportionment across Geographic_Units, detection gap flag and clear
    - _Requirements: 27.3, 27.4, 27.9, 27.14_

- [ ] 26. Implement imagery privacy, retention and data residency
  - [ ] 26.1 Implement Raw_Imagery access control in `services/common/imagery`
    - Access only for Information_Officer, uploading Drone_Operator and holders of an access approval naming the user and file or Flight_Request; approvals and revocations; access and denial audit; Blurred_Imagery-only serving and no image before blurring
    - _Requirements: 23.8, 28.3, 28.4, 28.11_
  - [ ] 26.2 Implement Raw_Imagery retention deletion
    - Celery Beat job deleting Raw_Imagery objects, backups and replicas by the configured retention end (S3 lifecycle rules plus explicit delete), with audit per deletion
    - _Requirements: 28.2, 28.10_
  - [ ] 26.3 Implement data-residency policy checks in `infra/`
    - Policy-as-code checks (for example OPA/Conftest on IaC) asserting personal data, Raw_Imagery, Blurred_Imagery, Signals, backups and replicas use only South African regions; run in CI
    - _Requirements: 17.6, 28.8_
  - [ ] 26.4 Implement the Information_Officer portal pages in `apps/portal/app/(privacy)`
    - DPIA approval, Raw_Imagery access approvals and revocation, access log view
    - _Requirements: 28.1, 28.3, 28.5_
  - [ ]* 26.5 Write property test for Raw_Imagery access restriction
    - **Property 30: Raw_Imagery access restriction**
    - **Validates: Requirements 28.3, 28.4, 28.11**
  - [ ]* 26.6 Write retention deletion test with a controllable clock
    - _Requirements: 28.2_

- [ ] 27. Wire services together and add end-to-end tests
  - [ ] 27.1 Wire all components for local and CI environments
    - Docker Compose for PostGIS, Kafka/Redpanda, Redis, Keycloak, MinIO, Martin and all services and apps; seed pilot Geographic_Hierarchy, Authorities, Road_Segments and SLAs; register all event consumers and Celery Beat schedules
    - _Requirements: 3.14, 19.2, 20.7_
  - [ ]* 27.2 Write integration tests for the ingestion and fusion pipeline
    - One payload per Signal_Source type through Ingestion_Gateway → Event_Bus → Signal_Parser → Fusion_Engine; Waze sandbox CIFS publish/retrieve; SAWS post-storm request creation
    - _Requirements: 20.1, 20.2, 20.7, 23.2, 24.1, 26.1_
  - [ ]* 27.3 Write Playwright end-to-end tests for the core flows
    - Lite web report → triage verify → routing → Work_Order close → Campaign_Dashboard update; remote candidate confirm → Work_Order
    - _Requirements: 4.1, 5.6, 6.2, 10.7, 3.14, 24.8_
  - [ ]* 27.4 Write load test scripts for dashboard and reporting targets
    - Locust scripts: 1,000,000 seeded Incidents with p95 drill-down under 5 s; Report confirmation within 3 s at the 50,000 and 250,000 per day tiers with zero loss
    - _Requirements: 3.13, 4.8, 19.3, 19.4, 19.5_

- [ ] 28. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP; core implementation tasks are never optional.
- Each task references specific acceptance criteria for traceability.
- Each property test lives in its own test file in the owning service's `tests/` folder, carries the `Feature: national-pothole-management, Property {n}` tag and runs at least 100 examples.
- PostGIS-dependent property tests (Properties 9, 10, 12, 15) use the Testcontainers fixture from task 1.4.
- Availability, backup power and restore-time targets (Requirements 19.1, 19.2, 19.6, 19.7) are operational measures and are not coding tasks in this plan.
- Checkpoints ensure incremental validation; the Campaign drill-down is usable after task 13.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2"] },
    { "id": 2, "tasks": ["1.3", "1.4"] },
    { "id": 3, "tasks": ["2.1", "3.1", "4.1"] },
    { "id": 4, "tasks": ["2.2", "2.3", "2.4", "3.2", "3.9", "4.2", "4.3"] },
    { "id": 5, "tasks": ["3.3", "3.4", "3.5", "4.4", "4.5"] },
    { "id": 6, "tasks": ["3.6", "3.7", "3.8", "6.1"] },
    { "id": 7, "tasks": ["6.2"] },
    { "id": 8, "tasks": ["6.3", "6.4", "6.5", "6.6"] },
    { "id": 9, "tasks": ["6.7", "7.1", "8.1"] },
    { "id": 10, "tasks": ["7.2", "7.3", "7.4", "8.2", "8.3"] },
    { "id": 11, "tasks": ["7.5", "7.6", "7.7", "7.8", "8.4", "10.1"] },
    { "id": 12, "tasks": ["10.2", "10.4", "11.1"] },
    { "id": 13, "tasks": ["10.3", "10.5", "10.10", "10.11", "11.2", "11.8"] },
    { "id": 14, "tasks": ["10.6", "10.7", "10.8", "10.9", "10.12", "11.3"] },
    { "id": 15, "tasks": ["11.4", "11.5", "11.6", "11.7", "13.1", "14.1", "14.3"] },
    { "id": 16, "tasks": ["13.2", "14.2", "14.4", "14.5", "14.6", "15.1"] },
    { "id": 17, "tasks": ["13.3", "14.7", "15.2", "15.3", "15.5", "15.6"] },
    { "id": 18, "tasks": ["13.4", "15.4", "17.1"] },
    { "id": 19, "tasks": ["13.5", "13.6", "17.2", "18.1"] },
    { "id": 20, "tasks": ["17.3", "17.4", "17.5", "17.6", "17.7", "17.8", "18.2", "18.4"] },
    { "id": 21, "tasks": ["18.3", "19.1"] },
    { "id": 22, "tasks": ["19.2", "19.3", "19.4", "19.5", "19.6"] },
    { "id": 23, "tasks": ["19.7", "19.8", "19.9", "21.1"] },
    { "id": 24, "tasks": ["21.2", "21.3", "21.5", "24.1"] },
    { "id": 25, "tasks": ["21.4", "21.6", "21.7", "21.8", "22.1", "24.2", "24.4", "24.5"] },
    { "id": 26, "tasks": ["22.2", "23.1", "24.3"] },
    { "id": 27, "tasks": ["22.3", "22.4", "23.2", "24.6", "26.1"] },
    { "id": 28, "tasks": ["22.5", "23.3", "25.1"] },
    { "id": 29, "tasks": ["23.4", "23.5", "25.2"] },
    { "id": 30, "tasks": ["25.3", "26.2", "26.3", "26.5"] },
    { "id": 31, "tasks": ["25.4", "25.5", "26.4", "26.6"] },
    { "id": 32, "tasks": ["27.1"] },
    { "id": 33, "tasks": ["27.2", "27.3", "27.4"] }
  ]
}
```
