# Design Document

## Overview

RoadFix SA is a national pothole management platform that unifies manual reporting and remote/passive detection into one verified Incident register, shared across SANRAL's Vala Zonke War Room, the 9 provincial roads departments, the metros and the district and local municipalities. This document describes how the Platform satisfies Requirements 1–28 of `requirements.md`.

All apps and portals are written in TypeScript (React + Next.js on the web, React Native for mobile). All AI, data and backend services, and the Edge_Kit on-device software, are written in Python (FastAPI, SQLAlchemy, PyTorch/ONNX). PostgreSQL with PostGIS is the database.

The design is anchored to the companion "Design Thinking and Reference Architecture: Remote Pothole Detection Platform". It applies that document's architecture principles AP-1 to AP-8, its layered building blocks (Sensing, Ingestion, Data, Intelligence, Application, Experience, Integration, Cross-cutting), and its reference frameworks (TOGAF ADM views, the C4 model, the cloud Well-Architected pillars, event-driven and data-lakehouse patterns, OGC/ISO 19100 geospatial standards and MLOps).

### Design goals and principle mapping

| Principle (design doc) | How the design applies it | Primary requirements |
|---|---|---|
| AP-1 Sense once, use many | One shared Incident and Candidate_Incident store; Authorities subscribe to their Road_Segments; campaign roll-up reads one register | R1, R3, R6, R24, R27 |
| AP-2 Government owns the data | Open formats (GeoJSON RFC 7946, canonical Signal JSON, CIFS); REST + event APIs; SA data residency | R7, R17.6, R21, R28.8 |
| AP-3 Signals are not incidents until fused | Signals create Candidate_Incidents; only a Triage_Officer confirmation (or bounded auto-verify) creates a verified Incident | R20.8, R24 |
| AP-4 API-first, event-driven | Ingestion_Gateway + Event_Bus; every state change is an event; documented REST APIs | R20, R24, R19 |
| AP-5 Privacy by design | Edge blurring on Edge_Kit and drone imagery; Raw_Imagery short retention; pseudonymous device IDs; anonymised public outputs | R20.9, R22.2, R28 |
| AP-6 Offline / low-bandwidth first | Store-and-forward on Field_App, Edge_Kit and reporter devices; USSD/WhatsApp fallback; 3G/500 KB budgets | R4, R10.3, R19, R22.5 |
| AP-7 Interoperate with what exists | Two-way Waze for Cities (CIFS); GeoJSON exchange with the Demarcation Board; Vala Zonke extension | R7, R26 |
| AP-8 Explainable AI, human in the loop | Confidence_Score shown; officer confirms before dispatch; versioned, drift-monitored Detection_Models | R24, R25 |

### Reference technology stack (fixed languages, portable hosting)

The building-block technologies in the companion document are indicative. The user has fixed the languages and database: **TypeScript** for every app and portal, **Python** for every AI, data and backend service, and **PostgreSQL with PostGIS** as the database. The stack below runs on SITA infrastructure, a SANRAL environment, or a certified South African public-cloud region without rework. Hosting remains an open question (Assumptions 19); every choice keeps personal data and imagery inside South Africa (R17.6, R28.8).

**Language split.** TypeScript owns everything a person touches through a screen. Python owns everything behind the API, including the AI and data pipelines, because the detection, geospatial and data libraries (PyTorch, ONNX Runtime, Shapely, pyproj, GeoAlchemy2) are Python-native and one backend language keeps the domain model in one place. The two sides meet only at OpenAPI contracts and event schemas (AP-4).

| Concern | Reference choice | Rationale |
|---|---|---|
| Web portals (TypeScript) | React + Next.js (App Router), TypeScript strict mode | Campaign_Dashboard, Authority_Dashboard, Public_Map, War Room, Platform_Administrator, Information_Officer, Model_Reviewer and Drone_Operator portals share one component library; server-side rendering keeps the Public_Map fast and indexable without sign-in (R14) |
| Lite web app (TypeScript) | Next.js progressive web app with a service worker and IndexedDB queue | Low-bandwidth reporting with offline queue and ordered flush (R4.4, R19, AP-6) |
| Mobile apps (TypeScript) | React Native (Expo) for the public reporter app and the Field_App; SQLite-backed offline store; in-app camera capture with GPS and timestamp | One codebase for Android and iOS; offline-first store-and-forward (R4.4, R10.3); in-app photo evidence for Work_Order close (R10.4) |
| Maps (TypeScript) | MapLibre GL JS (web) and MapLibre React Native (mobile), consuming vector tiles | Open-source, no vendor lock-in (AP-2); drill-down maps and Public_Map (R3.11, R14) |
| Front-end data access (TypeScript) | Typed API client generated from the services' OpenAPI documents (openapi-typescript + a thin fetch wrapper), TanStack Query for caching, Zod for runtime validation at the client boundary | Front ends cannot drift from the API contract; generated types live in `packages/api-client` |
| Backend services (Python) | Python 3.12, FastAPI + Pydantic v2, served by Uvicorn | OpenAPI generated from the code; Pydantic validates input at every trust boundary |
| Persistence (Python) | SQLAlchemy 2.x + GeoAlchemy2; Alembic migrations; psycopg 3 | Typed ORM with PostGIS geometry types; versioned schema migrations in `db/` |
| Geospatial (Python) | Shapely 2, pyproj, PostGIS functions (`ST_Contains`, `ST_DWithin`, `ST_Distance` on geography) | Single source for containment, 30 m road matching and merge distance (R1, R5, R6, R24) |
| Event bus | Kafka-compatible streaming (Apache Kafka or Redpanda), partitioned by Geographic_Unit; Python client confluent-kafka | AP-4; store-and-forward buffering for the Ingestion_Gateway (R20.10) |
| Scheduled and background jobs (Python) | Celery with Celery Beat (Redis broker) | Escalation timers, SLA checks, Waze polling (≤5 min), retention deletion, notification retries (R8, R13.6, R20.2, R28.2) |
| Database | PostgreSQL 16 + PostGIS 3 | Operational store, roll-up aggregate tables and hierarchy closure table, Audit_Log (see Data Models) |
| Analytics store | Deferred for the pilot. Raw Signals and imagery metadata live in time-partitioned PostgreSQL tables; a lakehouse (object storage + Apache Iceberg) is added later when Signal volume or retention exceeds what PostgreSQL partitions handle comfortably | Fewer moving parts for the pilot; dashboards do not depend on it |
| Object storage | S3-compatible, SA region, lifecycle rules; Python client boto3 | Raw_Imagery retention/deletion (R28.2); Blurred_Imagery |
| Map services | Vector tiles served from PostGIS by Martin (or pg_tileserv), cached at the edge | Public_Map and dashboards (R3.11, R14) |
| Identity | OIDC provider with MFA (for example Keycloak), RBAC enforced in each FastAPI service | R17 access control |
| AI models (Python) | PyTorch for training; export to ONNX; ONNX Runtime (server) and ONNX Runtime / TensorRT (edge) for inference; OpenCV for image handling | Same model artefact runs in the drone pipeline and on the Edge_Kit (R22, R23, R25) |
| Model lifecycle (Python) | MLflow Tracking + Model Registry; evaluation and promotion jobs in Python | Versioning, approval gates, drift monitoring, rollback (R25) |
| Edge_Kit software (Python) | Python 3 on a Jetson-class or NPU device: ONNX Runtime / TensorRT inference, OpenCV face and plate blurring, SQLite store-and-forward queue, mTLS upload with the device certificate | Python is chosen for the Edge_Kit because the detection and blurring models are Python-native and share code with the drone pipeline; it has no user interface, so the TypeScript rule for apps does not apply (R22) |
| Testing | Hypothesis + pytest (Python); fast-check + Vitest (TypeScript; Jest only where React Native tooling requires it); Playwright for web end-to-end; axe-core (via @axe-core/playwright) for WCAG checks | See Testing Strategy |

## Architecture

### C4 Level 1 — System context

```mermaid
graph TB
    subgraph Reporters
        Citizen[Citizen / Fleet driver]
        Official[Field supervisor / Inspector / Contractor]
    end
    subgraph Authority_Users
        Triage[Triage_Officer]
        RM[Roads_Manager]
        WRO[War_Room_Operator]
        Admin[Platform_Administrator]
        Aud[Auditor]
        IO[Information_Officer]
        MR[Model_Reviewer]
    end
    DroneOp[Drone_Operator]

    Platform((RoadFix SA Platform))

    Citizen -->|app, lite web, WhatsApp, USSD, call centre| Platform
    Official -->|Field_App| Platform
    Triage --> Platform
    RM --> Platform
    WRO --> Platform
    Admin --> Platform
    Aud --> Platform
    IO --> Platform
    MR --> Platform
    DroneOp -->|flight plans, imagery| Platform

    Waze[Waze for Cities / Google Maps]
    Telematics[Fleet telematics & insurer/e-hailing apps]
    EdgeKits[Edge_Kits on vehicles]
    Drones[National_Drone_Panel]
    SAWS[SAWS weather warnings]
    MDB[Municipal Demarcation Board]
    ValaZonke[Vala Zonke / metro systems]

    Waze <-->|alerts in / hazards & closures out CIFS| Platform
    Telematics -->|shock & vibration Signals| Platform
    EdgeKits -->|detection messages + Blurred_Imagery| Platform
    Drones -->|survey imagery| Platform
    SAWS -->|rainfall/flood warnings| Platform
    MDB -->|GeoJSON boundaries| Platform
    Platform <-->|two-way integration| ValaZonke

    Public[Public / Auditor-General] -->|Public_Map, open data| Platform
```

### C4 Level 2 — Container view (by building-block layer)

```mermaid
graph TB
    subgraph Experience["Experience - TypeScript"]
        PubMap["Public_Map - Next.js + MapLibre"]
        CampDash["Campaign_Dashboard - Next.js"]
        AuthDash["Authority_Dashboard - Next.js"]
        AppWeb["Reporter app + Field_App - React Native; lite web - Next.js PWA"]
    end
    subgraph Sensing
        Channels[Reporter channels: app, WhatsApp, USSD, call centre]
        EdgeKit["Edge_Kit edge AI - Python, ONNX Runtime"]
        DroneCap[Drone capture]
        PartnerFeeds[Partner feed + Waze connectors]
    end
    subgraph Ingestion["Ingestion - Python"]
        Gateway[Ingestion_Gateway]
        Bus[(Event_Bus)]
    end
    subgraph Application["Application - Python FastAPI services"]
        ReportSvc[Reporting_Service]
        Dedup[Dedup_Service]
        Routing[Routing_Engine]
        Risk[Risk_Engine]
        Escal[Escalation_Service]
        WOS[Work_Order_Service]
        QA[QA_Service]
        Finance[Finance_Module]
        CampMgr[Campaign_Manager]
        Notif[Notification_Service]
        FlightSvc[Flight_Request service]
    end
    subgraph Intelligence["Intelligence - Python, PyTorch/ONNX, MLflow"]
        Fusion[Fusion_Engine]
        DetModels[Detection_Models]
        ModelReg[Model_Registry / MLOps]
    end
    subgraph Data["Data - PostgreSQL + PostGIS"]
        OLTP[(PostGIS operational store)]
        Lake[("PostgreSQL aggregate + closure tables; partitioned Signals and imagery metadata (lakehouse deferred)")]
        ObjStore[(Object storage: Raw_Imagery / Blurred_Imagery)]
        Audit[(Audit_Log - append-only, hash-chained)]
    end
    subgraph Integration["Integration - Python"]
        GeoIO[Geo_Parser / Geo_Printer]
        SignalIO[Signal_Parser / Signal_Printer]
        WazeConn[Waze_Connector]
        ValaConn[Vala Zonke / ERP connectors]
    end
    subgraph CrossCutting
        IAM[IAM + MFA, RBAC]
        Obs[Logging, tracing, SIEM]
    end

    Channels --> ReportSvc
    AppWeb --> ReportSvc
    PartnerFeeds --> Gateway
    EdgeKit --> Gateway
    DroneCap --> FlightSvc
    Gateway --> Bus
    Bus --> SignalIO --> Fusion
    ReportSvc --> Dedup --> Routing --> Risk
    Fusion --> Dedup
    Routing --> Escal
    Risk --> WOS --> QA --> Finance
    CampMgr --> CampDash
    DetModels --> Fusion
    ModelReg --> DetModels
    WOS --> WazeConn
    Fusion --> WazeConn
    GeoIO --> OLTP
    Everything -.-> Audit
    ReportSvc --> OLTP
    Fusion --> OLTP
    CampDash --> Lake
```

### Repository and monorepo layout

One monorepo holds both languages. TypeScript workspaces are managed with pnpm and Turborepo; Python services are managed with uv, each with its own `pyproject.toml`. The OpenAPI documents produced by the FastAPI services are the contract between the two halves: CI regenerates `packages/api-client` from them and fails the build if the generated client changes without a commit.

```
roadfix-sa/
├── apps/                      # TypeScript
│   ├── reporter-mobile/       # React Native (Expo) public reporter app
│   ├── field-app/             # React Native (Expo) offline-capable Field_App
│   ├── lite-web/              # Next.js PWA lite web reporting
│   ├── portal/                # Next.js: Campaign_Dashboard, Authority_Dashboard, War Room,
│   │                          #   admin, Information_Officer, Model_Reviewer, Drone_Operator
│   └── public-map/            # Next.js server-rendered Public_Map
├── packages/                  # TypeScript shared code
│   ├── api-client/            # generated from services' OpenAPI (openapi-typescript)
│   ├── schemas/               # JSON Schema for events and canonical Signal, shared with Python
│   ├── ui/                    # shared React components, MapLibre wrappers
│   └── config/                # tsconfig, ESLint, Vitest presets
├── services/                  # Python (FastAPI / Celery / Kafka consumers)
│   ├── common/                # shared domain models, Audit_Log library, auth, DB session
│   ├── reporting/  dedup/  routing/  risk/  escalation/
│   ├── work-orders/  qa/  finance/  campaigns/  notifications/
│   ├── ingestion-gateway/  signal-io/  geo-io/  waze-connector/
│   ├── fusion/  flight-requests/  dashboard-aggregation/
│   └── mlops/                 # training, evaluation, MLflow registry jobs
├── edge/
│   └── edge-kit/              # Python on-device software (ONNX Runtime, OpenCV)
├── db/
│   ├── migrations/            # Alembic migrations (single schema owner)
│   └── seed/                  # Geographic_Hierarchy and reference data loaders
├── infra/                     # IaC, Helm charts, data-residency policy checks
└── tests/
    └── e2e/                   # Playwright + axe end-to-end and accessibility suites
```

Database schema has one owner: all migrations live in `db/migrations` and run through Alembic, so services never migrate tables independently.

### Architectural patterns

- **Event-driven core (AP-4).** The Ingestion_Gateway authenticates, rate-limits, de-duplicates and publishes every accepted payload to the Event_Bus. Downstream components (Signal_Parser, Fusion_Engine, analytics) consume independently. This decouples the always-on, high-availability Reporting_Service and Ingestion_Gateway (R19.1, R20.1) from back-office processing and provides the store-and-forward buffer for Event_Bus outages (R20.10, R20.13).
- **CQRS for dashboards.** Transactional writes land in PostGIS; the Campaign_Dashboard, Authority_Dashboard and Public_Map read from pre-aggregated, incrementally maintained roll-up tables held in PostgreSQL (a separate read schema, optionally on a read replica). A Python dashboard aggregation worker consumes Incident-status-change events and updates those tables. This is how the 5-second response over 1,000,000 Incidents is met (R3.13) while keeping the roll-up invariant exact (R3.9, R27.7).
- **Pipeline for detection (MLOps).** Signals → Fusion_Engine → Candidate_Incidents → human confirmation → Incidents. Detection_Models are versioned in the Model_Registry, evaluated, drift-monitored and rollback-capable (R25).
- **Geospatial authority.** PostGIS holds the Road_Ownership_Map and Geographic_Hierarchy boundaries; all spatial predicates (nearest segment within 30 m, inside/outside boundary, merge distance) are single-source (R1, R5, R6, R24).
- **Privacy at the edge (AP-5).** Blurring happens on the Edge_Kit and in the drone pipeline before Raw_Imagery leaves controlled custody; pseudonymisation happens at the Ingestion_Gateway before anything is published or stored (R20.9, R22.2, R28).

## Components and Interfaces

Each component maps to a glossary term in `requirements.md`. Responsibilities are listed with the requirements they own. Each component is tagged with its implementation language: **[Python]** services are FastAPI applications (or Celery workers for scheduled work) using Pydantic models, SQLAlchemy 2.x + GeoAlchemy2 and the shared `services/common` library; **[TypeScript]** apps and portals use React (Next.js on the web, React Native on mobile) and call the backend only through the generated `packages/api-client`.

### Component language map

| Component | Language | Runtime / key libraries |
|---|---|---|
| Public reporter mobile app, Field_App | TypeScript | React Native (Expo), SQLite offline queue, MapLibre React Native |
| Lite web app | TypeScript | Next.js PWA, service worker, IndexedDB queue |
| Campaign_Dashboard, Authority_Dashboard, Public_Map | TypeScript | Next.js, MapLibre GL JS, TanStack Query |
| War Room, Platform_Administrator, Information_Officer, Model_Reviewer, Drone_Operator portals | TypeScript | Next.js, shared `packages/ui` components |
| Reporting_Service, Dedup_Service, Routing_Engine, Risk_Engine, Work_Order_Service, QA_Service, Finance_Module, Campaign_Manager, Flight_Request service | Python | FastAPI, Pydantic v2, SQLAlchemy 2.x, GeoAlchemy2, Shapely |
| Escalation_Service, Notification_Service | Python | FastAPI + Celery Beat timers and retry tasks |
| Ingestion_Gateway, Waze_Connector | Python | FastAPI, confluent-kafka; Waze polling as a Celery Beat task |
| Signal_Parser / Signal_Printer, Geo_Parser / Geo_Printer | Python | Pydantic v2 models, Shapely, pyproj; CIFS via lxml |
| Fusion_Engine | Python | Kafka consumer, PostGIS `ST_DWithin` queries |
| Detection_Models, Model_Registry / MLOps | Python | PyTorch, ONNX, ONNX Runtime, MLflow |
| Edge_Kit on-device software | Python | ONNX Runtime / TensorRT, OpenCV, SQLite queue, mTLS client |
| Audit_Log | Python | Shared library + PostgreSQL append-only table, SHA-256 hash chain |
| Dashboard aggregation worker | Python | Kafka consumer maintaining PostgreSQL aggregate and closure tables |

### Sensing and reporter channels

- **Reporting_Service** [Python] (R4, R13, R19.1, R19.3–R19.5). Receives Reports from mobile app, lite web app, WhatsApp, USSD and call centre; validates GPS/photos/description; compresses to ≤500 KB; issues reference numbers; records channel; manages the 20-Report offline queue and ordered upload. Exposes `POST /reports`, `POST /reports/batch` (offline flush), `GET /reports/{ref}`.
- **Edge_Kit** [Python] (R22). On-vehicle edge AI that detects potholes, blurs faces/plates on-device, discards unblurred and non-detection frames within 60 s, store-and-forwards detection messages + Blurred_Imagery, authenticates uploads with a signed device Partner_Credential, and installs approved Detection_Model versions.
- **Drone capture / Flight_Request service** [Python; Drone_Operator portal in TypeScript] (R23). Generates Flight_Requests from four triggers (scheduled, post-storm, low-confidence, repair audit), offers them to credential-valid National_Drone_Panel operators, enforces VLOS-only, runs the blur→photogrammetry→detection pipeline, records cost into Detection_Cost.

### Ingestion

- **Ingestion_Gateway** [Python] (R20). Authenticates Partner_Credentials, enforces per-source rate limits, returns ingestion identifiers, de-duplicates by (Signal_Source id, source event id), pseudonymises device/phone/driver/vehicle identifiers, publishes to the Event_Bus, and retains payloads during Event_Bus outages (≤24 h). Exposes `POST /ingest`.
- **Waze_Connector** [Python] (R20.2, R26). Pulls Waze for Cities alerts at ≤5-minute intervals (skipping already-seen Waze alert ids) and publishes pothole hazards and closures back to Waze for Cities in CIFS.
- **Event_Bus** [infrastructure: Kafka or Redpanda; event schemas versioned in `packages/schemas`] (R20.10). Kafka-compatible durable log; ordered, at-least-once delivery; partitioned by Geographic_Unit.

### Integration / serialization

- **Signal_Parser / Signal_Printer** [Python] (R21). Parse accepted payloads (Waze, telematics/vibration, Edge_Kit, drone) into the canonical Signal record; print canonical Signal JSON; guarantee the print→parse round-trip (R21.7).
- **Geo_Parser / Geo_Printer** [Python] (R7). Parse/print GeoJSON RFC 7946 (WGS84) for Road_Segments and Geographic_Unit boundaries; guarantee the parse→print→parse round-trip (R7.7).
- **Vala Zonke / ERP connectors** [Python]. Out-of-pilot-scope stubs, interface-ready (AP-7).

### Intelligence

- **Fusion_Engine** [Python] (R24). Links each Signal to the nearest open Incident, else nearest open Candidate_Incident, else creates a Candidate_Incident; keeps the one-link invariant; recalculates Confidence_Score (monotone in new source types) and suggested Severity; enqueues to the remote verification queue at the review threshold; performs bounded auto-verification.
- **Detection_Models** [Python: PyTorch training, ONNX artefacts] (R22, R23, R25). Versioned CV/vibration models for Edge_Kit and drone detection types.
- **Model_Registry / MLOps** [Python: MLflow; Model_Reviewer portal in TypeScript] (R25). Version lifecycle (candidate/approved/retired), evaluation gates, drift alerts, auto-verify precision guard, rollback.
- **Risk_Engine** [Python] (R9). Computes the 0–100 Risk_Score (monotone in Severity), using Authority-configured weights, recalculates on input/weight change, marks "partial" on missing factors.

### Application / workflow

- **Dedup_Service** [Python] (R5, R24.13). Merges Reports into the nearest open Incident within merge distance, else creates a new Incident (possibly from a Candidate_Incident); idempotent; keeps linked-Report-count invariant.
- **Routing_Engine** [Python] (R6). Assigns verified Incidents to the owning Authority of the nearest Road_Segment within 30 m; flags ambiguous ownership / no road match to the War_Room triage queue; blocked when SLA config missing (R18.7).
- **Escalation_Service** [Python, Celery Beat timers] (R6.10, R8). Three-tier acknowledgement escalation; SLA_Breach marking; dispute escalation after 5 working days.
- **Work_Order_Service** [Python] (R10, R24.11, R26.10). Creates/closes Work_Orders; enforces accreditation, evidence (before/after photo, GPS ≤30 m, timestamp order), approved methods, cost ranges; creates cold-mix follow-ups; records planned closures.
- **QA_Service** [Python] (R11, R23.4). Selects inspections (all High/Critical + sampled Low/Medium), tracks warranty, reopens failed repairs at R0, triggers repair-audit Flight_Requests.
- **Finance_Module** [Python] (R12, R27.4, R27.6). Budget_Allocation and Spend tracking with the spend invariant; Detection_Cost recording; cost-per-repair reporting.
- **Campaign_Manager** [Python] (R2). Campaign lifecycle, scope validation, participation, status transitions.
- **Notification_Service** [Python, Celery retry tasks] (R13). One message per reporter per status change through the reporter's latest channel; retry up to 3×; recipient-only data.

### Experience

- **Campaign_Dashboard** [TypeScript: Next.js + MapLibre GL JS; metrics served by the Python dashboard aggregation service] (R3, R27). National→Province→Municipality→Urban/Rural drill-down; Campaign_Metrics + Detection_Coverage_Metrics; roll-up invariant; filters; CSV export; 5 s / 1M target.
- **Authority_Dashboard** [TypeScript: Next.js] (R15, R8.6, R11.6). Per-Authority backlog, repair times, costs, contractor performance, SLA breach list, inspection-overdue flags.
- **Public_Map** [TypeScript: Next.js server-rendered + MapLibre GL JS] (R14). Anonymised open/repaired Incidents and Authority performance; WCAG 2.1 AA; no sign-in.
- **Role portals** [TypeScript: Next.js] (R6, R17, R23, R24, R25, R28). War Room triage and verification queues, Platform_Administrator configuration and user management, Information_Officer Raw_Imagery access approvals, Model_Reviewer evaluation and approval, and Drone_Operator flight acceptance and upload. Each portal is a route group in one Next.js app sharing `packages/ui` and `packages/api-client`; access is enforced server-side by the Python services, never only in the UI.
- **Reporter mobile app, lite web app and Field_App** [TypeScript: React Native (Expo) for mobile; Next.js PWA for lite web] (R4, R10, R13). Capture GPS, photos and description; compress to ≤500 KB on device; hold the offline queue and upload in order; Field_App captures in-app before/after evidence for Work_Order close.

### Cross-cutting

- **Audit_Log** [Python shared library + PostgreSQL] (R16). Append-only, hash-chained, write-before-confirm, 5-year retention, integrity check.
- **IAM** [OIDC provider; enforcement in Python FastAPI dependencies; Platform_Administrator portal in TypeScript] (R17). RBAC with the 11 roles, MFA for all non-public roles, Authority scoping, SA residency of personal data.
- **Platform configuration** [Python] (R18). Per-Authority SLAs, merge distance, sample rate, warranty, risk weights; defaults; immutability for in-flight Incidents.

### Key interface contracts

| API | Method | Owner | Key requirements |
|---|---|---|---|
| `POST /reports` | Create Report | Reporting_Service | R4.1, R4.3, R4.8–R4.10 |
| `POST /ingest` | Submit Signal payload | Ingestion_Gateway | R20.1, R20.4–R20.6 |
| `GET /signals/export` | Canonical Signal JSON export | Signal_Printer | R21.8, R21.9 |
| `POST /geo/import`, `GET /geo/export` | GeoJSON exchange | Geo_Parser/Printer | R7 |
| `POST /incidents/{id}/verify` | Verify + grade | Triage workflow | R5.6, R24.8 |
| `POST /work-orders`, `POST /work-orders/{id}/close` | Work order lifecycle | Work_Order_Service | R10 |
| `GET /campaigns/{id}/metrics?unit=&filters=` | Drill-down metrics | Campaign_Dashboard | R3, R27 |
| `POST /flight-requests/{id}/approve` | Approve flight | Flight_Request service | R23.5 |
| CIFS feed (XML) | Publish hazards/closures | Waze_Connector | R26 |
| `GET /audit/integrity` | Hash-chain check | Audit_Log | R16.3 |

## Data Models

### Core entities (PostGIS operational store)

```mermaid
erDiagram
    GEOGRAPHIC_UNIT ||--o{ GEOGRAPHIC_UNIT : parent_of
    GEOGRAPHIC_UNIT ||--o{ INCIDENT : locates
    AUTHORITY ||--o{ ROAD_SEGMENT : owns
    ROAD_SEGMENT }o--|| AUTHORITY : owned_by
    INCIDENT ||--o{ REPORT : merges
    INCIDENT ||--o{ SIGNAL : links
    CANDIDATE_INCIDENT ||--o{ SIGNAL : links
    INCIDENT }o--|| AUTHORITY : assigned_to
    INCIDENT ||--o{ WORK_ORDER_LINE : included_in
    WORK_ORDER ||--o{ WORK_ORDER_LINE : contains
    WORK_ORDER }o--|| CONTRACTOR : assigned_to
    INCIDENT ||--o{ INSPECTION : inspected_by
    SIGNAL }o--|| SIGNAL_SOURCE : from
    SIGNAL }o--|| DETECTION_MODEL : produced_by
    FLIGHT_REQUEST ||--o{ SIGNAL : yields
    CAMPAIGN ||--o{ CAMPAIGN_TARGET : has
    AUTHORITY ||--o{ BUDGET_ALLOCATION : holds
    AUTHORITY ||--o{ DETECTION_COST : incurs
```

### Geographic_Hierarchy (R1)

Four node levels in a single adjacency table: National (1) → Province (9) → Municipality (Metro/District/Local) → Settlement_Area (Urban/Rural per Metro and Local Municipality). Constraints enforce: every Municipality has exactly one parent Province; every Local Municipality has exactly one parent District in the same Province; every Metro and Local Municipality has exactly one Urban and one Rural node (R1.1–R1.3). Boundary polygons (from GeoJSON import) back the point-in-polygon assignment in R1.4–R1.5; urban boundaries drive Urban/Rural classification.

**Assignment pipeline (R1.4–R1.6).** On Incident creation an asynchronous job (target ≤60 s) runs `ST_Contains` against Municipality and urban-boundary polygons: exactly-one match → assign Province/Municipality/Settlement_Area; zero or many → flag `unlocated`, leave assignment empty, enqueue to War_Room triage, exclude from all Campaign_Metrics.

### Roll-up aggregation model (R3.9, R3.13, R27.7)

The drill-down must (a) return any level within 5 s over 1M Incidents and (b) keep the exact roll-up invariant: every parent count/Rand metric equals the sum over its children, with Province = Σ(Metro + Local), National = Σ(9 Provinces) + separate `unlocated`, and District = Σ(its Local Municipalities' Urban + Rural).

Approach: a **PostgreSQL aggregate table keyed by (campaign_id, geographic_unit_id, metric)**, in a dedicated read schema, maintained incrementally by the Python dashboard aggregation worker from Incident-status-change events on the Event_Bus (≤15-minute freshness, R3.14). Leaf values are stored at the Settlement_Area level (the only level where Incidents actually live); parent values are computed by summation over the hierarchy closure table, so the roll-up invariant holds by construction for additive metrics. Non-additive metrics (shares, medians, per-Incident cost, SLA rate) are **recomputed at each node from that node's underlying leaf facts, never summed or averaged from children** (R27.7). A closure table (ancestor, descendant, depth) makes any subtree sum an indexed range scan. The `unlocated` bucket is held outside the provincial tree and surfaced only at the national node (R1.6, R3.9).

**Meeting 5 s over 1M Incidents in PostgreSQL.** The national hierarchy has roughly 270 municipalities and about 500 Settlement_Areas, so a subtree sum touches at most a few thousand aggregate rows regardless of Incident count. Filtered queries (Severity, status, Signal_Source, date range) read a second aggregate table keyed by (campaign_id, settlement_area_id, severity, status, source_type, day), indexed on (campaign_id, settlement_area_id) and joined to the closure table. Non-additive metrics (medians, SLA rates) are computed from a narrow per-Incident fact table partitioned by campaign, indexed on settlement_area_id. A periodic Celery job reconciles aggregates against the fact table and alerts on any mismatch. If load tests show the target is at risk, the fallback is PostgreSQL materialised views refreshed `CONCURRENTLY` or a read replica dedicated to dashboards; the lakehouse is not required for the dashboards.

**Raw Signals and imagery metadata.** For the pilot these live in PostgreSQL tables partitioned by month (declarative partitioning), with old partitions detached and archived to object storage as Parquet. The lakehouse (object storage + Apache Iceberg) is deferred until Signal volume or analytical workloads (model training sets, long-range trend analysis) outgrow this.

### Signal and detection models

- **Signal** (R21.1): ingestion id, Signal_Source, source type, source event id, GPS, observation ts, ingestion ts; optional shock magnitude, Detection confidence (0–100), Detection_Model version, area (0.01–1000 m²), depth (1–500 mm), Blurred_Imagery refs. Device/phone/driver/vehicle identifiers are never stored — only the pseudonymous device identifier (R20.9).
- **Candidate_Incident** (R24): state (open/confirmed/rejected/expired/converted), Confidence_Score, suggested Severity, location = first linked Signal's GPS.
- **Detection_Model / Model_Registry** (R25.1): version id, training-data ref, precision/recall, separate Urban/Rural results, approver + date, release date, status, detection type (Edge_Kit/drone).

### Audit_Log (R16)

Append-only table; each row carries actor, action type, record id, previous value, new value, SAST timestamp, and `entry_hash = H(prev_hash || canonical(row_without_hash))`. A broken, inserted or removed row fails the chain re-computation in the integrity check (R16.3). Rows younger than 5 years cannot be deleted; attempts to mutate a row are themselves recorded as new rows (R16.7).

### Configuration and finance

- **Authority config** (R18): acknowledgement SLA, repair SLA per Severity, merge distance, inspection sample rate, Warranty_Period, risk weights, plus remote-detection thresholds (review, auto-verify, waiting, expiry, detection gap fraction). In-flight Incidents/Work_Orders snapshot the config in force at creation (R18.5).
- **Budget_Allocation / Spend / Detection_Cost** (R12, R27.4/27.6): Rand amounts keyed by Authority and financial year (1 Apr–31 Mar for SANRAL/provinces, 1 Jul–30 Jun for municipalities); Spend split across Geographic_Units with the spend invariant (R12.9).

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

These properties were derived from the prework analysis of the acceptance criteria. After property reflection, criteria that one property already implies (for example, the Settlement_Area roll-up and the national roll-up are one roll-up family; the per-source coverage roll-up reuses the same invariant) were consolidated so each property below carries unique validation value. Performance, availability, data-residency and accessibility criteria were classified as integration/infrastructure tests, not properties, and appear in the Testing Strategy.

**Serialization and parsing round-trips**

### Property 1: GeoJSON round-trip
*For all* valid sets of Road_Segment and Geographic_Unit boundary records, parsing then printing then parsing produces an equivalent set (same record count, identifiers, property values, and coordinates equal to within 0.0000001 degrees).

**Validates: Requirements 7.7**

### Property 2: Canonical Signal round-trip
*For all* valid Signal records, printing then parsing produces an equivalent Signal record (same field values, coordinates within 0.0000001 degrees, timestamps equal to the second).

**Validates: Requirements 21.7**

### Property 3: CIFS round-trip
*For all* hazard and closure records, formatting as CIFS then parsing the CIFS output produces an equivalent record (same field values, coordinates within 0.0000001 degrees, timestamps equal to the second).

**Validates: Requirements 26.5**

### Property 4: Rejected import leaves state unchanged
*For any* GeoJSON file the Geo_Parser rejects, every existing Road_Segment record, Geographic_Unit boundary record and Road_Ownership_Map entry is unchanged after the attempt.

**Validates: Requirements 7.2, 7.3, 7.4, 7.5**

**Aggregation and roll-up invariants**

### Property 5: Roll-up invariant for additive metrics
*For all* Geographic_Units with children, every additive count and Rand metric at a parent equals the sum of the same metric across its children, where a Province equals the sum of its Metro and Local Municipalities, a District equals the sum of its Local Municipalities, and the national total equals the sum of the 9 Provinces plus the separately held unlocated count. This holds for both Campaign_Metrics and Detection_Coverage_Metrics.

**Validates: Requirements 3.9, 27.7**

### Property 6: Non-additive metrics are recomputed, not summed
*For any* Geographic_Unit, each share, median, SLA compliance rate and per-Incident cost equals the value computed from that unit's own underlying Incidents and Rand amounts, which in general differs from any sum or average of the child values.

**Validates: Requirements 3.7, 3.8, 27.7**

### Property 7: Divisor-zero yields "no data"
*For any* metric defined as a ratio (SLA compliance rate, cost per repair, remotely-detected share, median time, per-source cost per Incident, Urban/Rural density), the Platform displays "no data" exactly when the defining divisor is zero, and a computed value otherwise.

**Validates: Requirements 3.7, 3.8, 25.5, 27.1, 27.2, 27.4, 27.8**

### Property 8: Unlocated Incidents are excluded everywhere but the separate count
*For any* population of Incidents, an Incident flagged unlocated contributes zero to every Geographic_Unit's Campaign_Metrics and appears only in the separately displayed unlocated count, whose value equals the number of unlocated Incidents.

**Validates: Requirements 1.6, 3.9**

**Geospatial assignment and routing**

### Property 9: Geographic assignment matches containment
*For any* Incident whose GPS location lies inside exactly one Municipality boundary, the Platform assigns that Municipality, its parent Province, and the Urban Settlement_Area if the location is inside the urban boundary else Rural; and *for any* location outside every boundary or inside more than one, the Platform flags it unlocated with empty assignment.

**Validates: Requirements 1.4, 1.5**

### Property 10: Routing selects the nearest owning Authority within 30 m
*For any* verified Incident, when a unique nearest Road_Segment lies within 30 m the Routing_Engine assigns the Incident to that segment's owning Authority; when two segments of different owners are equidistant (within 1 m) it flags ambiguous ownership; when no segment lies within 30 m it flags no road match; and the assigned Incident reaches status assigned.

**Validates: Requirements 6.2, 6.3, 6.4**

### Property 11: Road_Ownership_Map single-owner invariant
*For any* change to the Road_Ownership_Map, the change is accepted only if every Road_Segment retains exactly one owning Authority; any change leaving a segment with zero or more than one owner is rejected.

**Validates: Requirements 6.1**

**De-duplication and fusion**

### Property 12: Dedup merges into the nearest open Incident or creates one
*For any* Report and set of open Incidents, if the Report lies within the configured merge distance of at least one open Incident the Dedup_Service merges it into the nearest such Incident; otherwise it creates a new Incident with status received.

**Validates: Requirements 5.1, 5.2**

### Property 13: Dedup idempotence
*For any* set of Reports, applying the same merge distance again to the already-merged result produces the same set of Incidents with the same linked Reports.

**Validates: Requirements 5.3**

### Property 14: Linked-Report-count invariant
*For all* Incidents, the count of linked Reports equals the number of Reports merged into the Incident.

**Validates: Requirements 5.4**

### Property 15: Fusion links each Signal exactly once by precedence
*For any* Signal, the Fusion_Engine links it to the nearest open Incident within merge distance, else the nearest open Candidate_Incident within merge distance, else a new Candidate_Incident, breaking distance ties toward the earliest-created candidate; and every accepted Signal is linked to exactly one Candidate_Incident or one Incident.

**Validates: Requirements 24.1, 24.2**

### Property 16: Fusion idempotence
*For any* set of Signals, applying the same merge distance again to the already-fused result produces the same Candidate_Incidents with the same linked Signals.

**Validates: Requirements 24.3**

### Property 17: Confidence_Score bounds and monotonicity in new source types
*For any* Candidate_Incident the Confidence_Score is an integer from 0 to 100, and linking a Signal from a Signal_Source type not already present produces a score greater than or equal to the score before linking, evaluated at the same point in time.

**Validates: Requirements 24.4, 24.5**

### Property 18: Ingestion idempotence
*For any* payload whose (Signal_Source identifier, source event identifier) matches an already accepted payload, the Ingestion_Gateway creates no second Signal, publishes nothing further, and returns the original ingestion identifier.

**Validates: Requirements 20.6**

**Scoring and prioritisation**

### Property 19: Risk_Score bounds and Severity monotonicity
*For all* verified Incidents the Risk_Score is an integer from 0 to 100, and *for all* pairs of Incidents identical in every factor except Severity, the higher-Severity Incident receives a Risk_Score greater than or equal to that of the lower-Severity Incident.

**Validates: Requirements 9.1, 9.3**

**Finance invariants**

### Property 20: Spend invariant
*For all* Authorities and financial years, the sum of Spend across the Authority's Geographic_Units equals the sum of recorded repair costs on the Authority's Work_Orders closed in that financial year.

**Validates: Requirements 12.9, 12.4**

### Property 21: Budget split constraint
*For any* split of a Budget_Allocation across Geographic_Units, the split is accepted only if every amount names a unit within the Authority's jurisdiction and the sum does not exceed the Authority's allocation for that financial year; otherwise it is rejected and the stored allocation is unchanged.

**Validates: Requirements 12.2, 12.3**

**Audit integrity**

### Property 22: Audit hash-chain tamper detection
*For any* sequence of Audit_Log entries, the integrity check reports the chain intact; and after any single altered, removed or inserted entry, the check reports the chain broken and identifies the first broken entry.

**Validates: Requirements 16.2, 16.3**

### Property 23: Write-before-confirm atomicity
*For any* create, change, delete, approve or pay action, the action is confirmed to the actor only if its Audit_Log entry was recorded first; if the log write fails the action is rejected and the affected record is unchanged.

**Validates: Requirements 16.1, 16.6**

**Access control and privacy**

### Property 24: Role and Authority scope enforcement
*For any* user and any request for an Incident, Work_Order, Budget_Allocation, configuration value or user account outside the user's role permission set or Authority scope, the Platform denies the request, returns no content of the record, leaves it unchanged, and records the denied attempt in the Audit_Log.

**Validates: Requirements 15.5, 17.1, 17.2, 17.7**

### Property 25: Reporter data isolation in notifications
*For any* Incident with more than one linked reporter, each notification excludes the names, contact details and account identifiers of every reporter other than the recipient.

**Validates: Requirements 13.7**

### Property 26: Exactly one notification per reporter per status change
*For any* Incident with any graph of reporters and linked Reports, each registered reporter receives exactly one notification per Incident status change, sent through the channel of that reporter's most recent linked Report.

**Validates: Requirements 13.1, 13.4, 13.5**

### Property 27: Public_Map inclusion and anonymisation
*For any* set of Incidents, the Public_Map shows exactly those with status verified, assigned or scheduled as open and those that reached repaired or closed within the previous 12 months as repaired, excludes received, rejected and unlocated Incidents, and excludes reporter identifiers, submission channel and any photo not confirmed free of identifiable persons and plates.

**Validates: Requirements 14.1, 14.2, 14.4, 14.5**

### Property 28: Pseudonymisation of vibration and shock Signals
*For any* phone vibration or fleet telematics payload, no device identifier, phone number, account identifier, driver name or vehicle registration is stored or published; the stored pseudonymous device identifier is stable for one source device within any 24-hour window and differs across windows at least 24 hours apart.

**Validates: Requirements 20.9**

### Property 29: Waze output anonymisation
*For all* published hazard and closure records, the output excludes all reporter data, photos, Signal_Source identifiers and Contractor names.

**Validates: Requirements 26.6**

### Property 30: Raw_Imagery access restriction
*For any* retained Raw_Imagery file and any user, access is granted only if the user is the Information_Officer, the uploading Drone_Operator, or holds an access approval naming the user and the file or its Flight_Request; every other request is denied with no content returned and the denial is recorded.

**Validates: Requirements 28.3, 28.4, 28.11**

**Edge, ingestion and store-and-forward**

### Property 31: Edge_Kit uploads only blurred imagery
*For any* captured frame set, the Edge_Kit uploads only Blurred_Imagery and detection messages, retains no unblurred or non-detection frame beyond the deletion window, and uploads no image for a Detection whose blurring could not be completed.

**Validates: Requirements 22.2, 22.3, 22.10**

### Property 32: Ordered no-loss store-and-forward
*For any* sequence of accepted payloads during an Event_Bus outage of up to 24 hours, the Ingestion_Gateway retains every payload and, on recovery, publishes them in order of receipt without loss or duplication; and *for any* Edge_Kit reconnection, stored detection messages upload oldest-first.

**Validates: Requirements 20.10, 20.13, 22.5, 22.6**

### Property 33: Rate-limit rejects only the excess
*For any* stream of payloads from one Signal_Source, payloads within the configured rate limit are accepted and each payload beyond the limit is rejected with a retry interval, leaving already accepted payloads unchanged.

**Validates: Requirements 20.5**

### Property 34: Credential validation gate
*For any* payload, the Ingestion_Gateway creates a Signal and publishes to the Event_Bus only when the Partner_Credential is present, unexpired, unrevoked and validly signed; otherwise it rejects the payload, creates no Signal, publishes nothing and records the attempt.

**Validates: Requirements 20.1, 20.4**

**Signal parsing validation**

### Property 35: Signal parse accepts valid and rejects invalid payloads
*For any* accepted payload, the Signal_Parser produces a canonical Signal exactly when the payload matches a supported format and carries all required fields within range (source event id, GPS in range, observation timestamp not more than 5 minutes after ingestion, and any confidence/area/depth in range); otherwise it creates no Signal and records the rejection with each failing field.

**Validates: Requirements 21.1, 21.2, 21.3, 21.4**

**Lifecycle, SLA and escalation**

### Property 36: Three-tier acknowledgement escalation
*For any* unacknowledged assigned Incident, the escalation tier advances to the Roads_Manager after one acknowledgement SLA period, to the head of department after a second, and to the War_Room escalation queue after a third, measured from assignment.

**Validates: Requirements 8.2, 8.3, 8.4**

### Property 37: SLA_Breach marking and persistence
*For any* Incident, an SLA_Breach is marked exactly when the Incident has not reached repaired within the repair SLA for its Severity measured from verification, and the mark persists after the Incident is repaired.

**Validates: Requirements 8.5**

### Property 38: Reassignment resets acknowledgement, preserves repair SLA
*For any* reassignment, the acknowledgement SLA restarts from the reassignment time using the new Authority's value while the repair SLA stays measured from the original verification time.

**Validates: Requirements 8.7**

### Property 39: Work_Order status transitions and eligibility
*For any* Work_Order, creation sets each included Incident to scheduled and close sets each to repaired; an Incident that is not assigned to the Authority, not in an eligible status, already on another open Work_Order, or marked auto-verified-awaiting-confirmation is rejected and no Work_Order is created.

**Validates: Requirements 10.1, 10.7, 10.8, 24.11**

### Property 40: Repair evidence validation
*For any* Work_Order close request, it is accepted only if every Incident has a before and an after photo captured in-app with GPS within 30 m of the Incident and with the after timestamp not earlier than the before, and a repair cost within range; otherwise the close is rejected and the Work_Order stays open.

**Validates: Requirements 10.4, 10.9**

**QA and warranty**

### Property 41: Inspection sampling statistics
*For any* set of 1,000 or more repaired Low and Medium Incidents of one Authority, every repaired High and Critical Incident is selected for inspection and the selected share of Low and Medium repairs falls within 3 percentage points of the Authority's configured inspection sample rate.

**Validates: Requirements 11.1**

### Property 42: Warranty rework linkage at R0
*For any* new Incident created within the merge distance of a closed Incident whose Warranty_Period has not expired, the new Incident is linked to the original repair, assigned to the original Contractor and recorded at a repair cost of R0, with the most recent qualifying repair applied.

**Validates: Requirements 11.7**

### Property 43: Inspector independence
*For any* inspection result recorded by a user belonging to the Contractor or in-house team that performed the repair, the QA_Service rejects the result and leaves the Incident status unchanged.

**Validates: Requirements 11.5**

**Configuration**

### Property 44: Configuration range validation, defaults and snapshotting
*For any* configuration change, a value outside its allowed range causes the whole change to be rejected with the previous values kept; absent optional values take Platform defaults; an Authority missing the mandatory acknowledgement or Low repair SLA has routing blocked; and any Incident or Work_Order created before a change keeps the configuration in force at its creation.

**Validates: Requirements 18.3, 18.5, 18.6, 18.7**

**Candidate confirmation and auto-verification**

### Property 45: Candidate and auto-verify decision validity and state guards
*For any* Candidate_Incident, a confirmation creates a verified Incident with a valid Severity and a rejection sets it rejected; a decision with an invalid value, or any decision on a Candidate_Incident already confirmed, rejected, expired or converted, is refused and creates no Incident; and auto-verification creates a verified Incident only when enabled, the Confidence_Score reaches the auto-verify threshold and the suggested Severity is available, marking it awaiting confirmation.

**Validates: Requirements 24.8, 24.9, 24.10, 24.12, 24.17, 24.18**

### Property 46: Report converts a Candidate_Incident
*For any* Report received within the merge distance of a Candidate_Incident and of no open Incident, the Dedup_Service creates an Incident from that Candidate_Incident, links the Report and all the candidate's Signals, and sets the candidate to converted.

**Validates: Requirements 24.13, 5.2**

**Model lifecycle**

### Property 47: Model approval gates
*For any* Detection_Model version, approval succeeds only when evaluation precision is at least 90%, recall at least 80%, both Urban and Rural results are present, and (for Edge_Kit versions) a blurring result meeting 99% is recorded; otherwise approval is blocked and every failing condition is listed.

**Validates: Requirements 22.4, 25.1, 25.3, 25.9**

### Property 48: Detection version immutability
*For all* Detections, the recorded Detection_Model version stays unchanged after that version is retired or rolled back.

**Validates: Requirements 25.2**

### Property 49: Rollback selects the most recent earlier approved version
*For any* rollback of the deployed approved version, the Platform redeploys the most recent earlier approved version of the same detection type and retires the rolled-back version; if no earlier approved version of that type exists the rollback is rejected and the deployed version is unchanged.

**Validates: Requirements 25.8, 25.11**

**Waze hazard lifecycle**

### Property 50: At most one hazard per Incident with correct lifecycle
*For any* Incident lifecycle, at most one hazard is published to Waze for Cities at any time; a hazard is published when the Incident becomes verified, updated on Severity change, and removed when the Incident becomes repaired or rejected.

**Validates: Requirements 26.1, 26.2, 26.9**

## Error Handling

The Platform treats validation failure, infrastructure failure and authorisation failure as distinct categories, each with a consistent contract.

### Validation failures (reject whole, keep prior, name fields)

Every write that fails validation rejects the whole operation, leaves prior state unchanged, and returns a per-field error. This is uniform across GeoJSON import (R7.2–R7.5), Signal parsing (R21.2–R21.4), campaign definition (R2.4), reports (R4.3), configuration (R18.3), work orders (R10.4, R10.8, R10.9), budgets (R12.3), Detection_Cost (R27.12), flight completion (R23.14) and closure validation (R26.10). Bulk imports list up to the first 1,000 failing features plus a total count (R7.2). Property 4 guarantees the "keep prior state" half for imports.

### Infrastructure failures (degrade, retain, retry, recover)

- **Event_Bus outage:** the Ingestion_Gateway keeps accepting and buffering for up to 24 hours, then replays in order without loss; beyond capacity it rejects new payloads with a retry interval (R20.10, R20.13; Property 32).
- **Device offline:** reporter devices (≤20 Reports), Field_App and Edge_Kit (≥72 h) store-and-forward and upload in order on reconnect (R4.4, R10.3, R22.5; Property 32).
- **Signal_Source silence / Waze failures:** source marked degraded, Administrator notified, other sources continue; recovery clears the mark (R20.11, R20.12).
- **Notification delivery:** up to 3 retries within 60 minutes; final outcome recorded; Incident status unchanged (R13.6).
- **Waze publish failure:** retry every ≤5 minutes up to 2 hours, then notify the Administrator; Incident and Work_Order unchanged (R26.7).
- **Dashboard metric retrieval failure:** keep the previously displayed unit and metrics, show an unavailable message, allow retry (R3.17).
- **Audit_Log write failure:** reject the triggering action; never confirm an unlogged mutation (R16.6; Property 23).
- **Service outage:** restore within 4 hours with no loss of confirmed Reports, Incidents, Work_Orders or Audit_Log entries (R19.7).

### Authorisation failures (deny, no content, record)

Any request outside a user's role or Authority scope is denied, returns no record content, leaves the record unchanged, and is recorded in the Audit_Log (R17.7; Property 24). Raw_Imagery denials follow the same contract (R28.11; Property 30). MFA failures lock an account for 15 minutes after 5 consecutive failures (R17.8).

### State-guard failures

Decisions on Candidate_Incidents or Incidents already in a terminal or changed state (confirmed, rejected, expired, converted; auto-verified awaiting confirmation on a Work_Order) are refused with a message stating the current state and no state change (R24.11, R24.18; Properties 39, 45).

## Testing Strategy

The Platform uses a dual approach: property-based tests for universal properties over generated inputs, and example-based unit, integration and infrastructure tests for specific scenarios, external services and non-functional targets.

### Property-based testing

- **Scope.** Properties 1–50 above. These cover the pure and near-pure logic: serializers/parsers (GeoJSON, canonical Signal, CIFS), spatial assignment and routing, dedup and fusion invariants/idempotence/monotonicity, risk monotonicity, finance invariants, audit hash-chaining, access-control and privacy predicates, SLA/escalation timelines (via an injectable clock), configuration validation, and model-lifecycle gates.
- **Libraries.** Python: **Hypothesis** run by **pytest** (with custom Shapely-based strategies for geometry). TypeScript: **fast-check** run by **Vitest** (Jest only where React Native tooling requires it, via `@fast-check/jest`). Do not hand-roll a property-testing framework. Each property is implemented as a **single** property-based test.
- **Where each property lives.** Properties 1–50 test backend and Edge_Kit logic, so they are implemented in Python with Hypothesis inside the owning service's `tests/` folder (for example Property 22 in `services/common`, Property 31 in `edge/edge-kit`). fast-check is used for TypeScript-side logic that must agree with the backend: client-side offline queue ordering (mirrors Property 32 for the reporter app and Field_App), client-side photo compression to ≤500 KB (R4), and Zod parsing of the generated API types (round-trip of API payloads). These TypeScript tests reference the Python property they mirror.
- **Configuration.** Minimum 100 iterations per property test: Hypothesis `@settings(max_examples=100)` (a shared `ci` profile registered in `conftest.py`), fast-check `fc.assert(prop, { numRuns: 100 })`. External dependencies (Event_Bus, object storage, Waze feed, clock) are mocked or injected so that spatial/logic properties run in-memory and cheaply; PostGIS-dependent properties (9, 10, 12, 15) run against a disposable PostgreSQL + PostGIS container (Testcontainers), still at 100 examples, with each example rolled back in a transaction to keep runs fast.
- **Tagging.** Each property test carries a comment in the form **Feature: national-pothole-management, Property {number}: {property_text}** referencing the property above. In Python the tag is the first line of the test docstring plus a `@pytest.mark.property(number)` marker; in TypeScript it is a comment on the line above the `test(...)` call. Example:

```python
@pytest.mark.property(2)
@settings(max_examples=100)
@given(signal=signal_records())
def test_canonical_signal_round_trip(signal):
    """Feature: national-pothole-management, Property 2: For all valid Signal records,
    printing then parsing produces an equivalent Signal record."""
    assert equivalent(parse_signal(print_signal(signal)), signal)
```

```typescript
// Feature: national-pothole-management, Property 32: Ordered no-loss store-and-forward (client queue mirror)
test('offline queue uploads in order without loss', () => {
  fc.assert(fc.property(fc.array(reportArb, { maxLength: 20 }), (reports) => {
    expect(flushOrder(enqueueAll(reports))).toEqual(reports.map((r) => r.localId));
  }), { numRuns: 100 });
});
```
- **Generators of note.** Random GeoJSON feature collections (valid and malformed) for Properties 1, 4, 35; random polygon + interior/exterior point sets for Property 9; random Road_Segment fields around an Incident for Properties 10, 11; random Report/Signal clusters within and beyond merge distance for Properties 12–18; random hierarchy populations for Properties 5–8; random Audit_Log sequences with injected tampering for Property 22; random precision series for drift (covered by example/statistical tests below where sampling windows apply).

### Example-based unit tests

Python unit tests use pytest; TypeScript unit and component tests use Vitest with React Testing Library (React Native Testing Library for mobile). Specific transitions and messages that are not universal: default SLA values (R8.1), specific rejection-reason and Severity error messages (R5.8, R5.9), cold-mix follow-up creation (R10.6), BVLOS rejection (R23.7), the single 90%-budget alert edge (R12.7), and boundary edge cases feeding the generators (empty files, zero-length roads, exactly-at-threshold confidence).

### Statistical tests

Inspection sampling (Property 41 / R11.1) and auto-verify precision disable (R25.7) are verified with large generated samples asserting the share tolerance (within 3 percentage points over ≥1,000 repairs) and the disable trigger over the required minimum sample sizes.

### Integration tests (external services and wiring, 1–3 examples each)

- Waze for Cities CIFS publish/retrieve against a feed sandbox (R20.2, R26).
- SAWS warning intake mapping to Geographic_Units and post-storm Flight_Request creation (R23.2).
- GeoJSON exchange with representative Demarcation Board and SANRAL files.
- Ingestion_Gateway end-to-end: payload → Event_Bus → Signal_Parser → Fusion_Engine for one payload of each Signal_Source type.
- Model_Registry deploy/rollback to a drone pipeline and Edge_Kit install path (R22.8, R25.8).

### Infrastructure and non-functional tests

- **Performance (R3.13):** load test with 1,000,000 Incidents in PostgreSQL + PostGIS asserting 95th-percentile drill-down under 5 seconds at every level, with and without filters, measured end to end through the Next.js dashboard and the Python metrics API.
- **Throughput and no-loss (R19.3–R19.5):** load tests at the 50,000 / 250,000 / beyond tiers asserting 3-second confirmation over emulated 3G and zero Report loss.
- **Availability (R19.1, R19.2, R19.6, R19.7):** synthetic uptime monitoring over a calendar month, backup-power soak for an 8-hour outage, and restore-time drills.
- **Data residency (R17.6, R28.8):** infrastructure-as-code policy checks asserting personal data, Raw_Imagery, Blurred_Imagery and Signals only use South African storage regions.
- **Web end-to-end:** Playwright suites in `tests/e2e` cover reporting through the lite web app, triage and verification in the War Room portal, Work_Order close in the portal, and dashboard drill-down, against a seeded PostgreSQL + PostGIS environment.
- **Accessibility (R14.8):** automated scanning with axe-core through `@axe-core/playwright` on every Public_Map page and state (map, list, Incident detail, Authority performance), failing CI on any WCAG 2.1 A or AA violation, plus a manual WCAG 2.1 AA audit.
- **Security:** annual penetration test, MFA and lockout checks (R17.4, R17.8), and signed-certificate verification for Edge_Kits and drones (R22.7, R23.6).
- **Raw_Imagery retention (R28.2):** a scheduled-deletion test with a controllable clock asserting deletion by the retention end and an Audit_Log deletion record.

### Deployment recommendation (pilot to national scale)

Start on the design-document pilot footprint — one metro (high traffic and existing systems), one district with a rural local municipality (low connectivity), and one SANRAL freight corridor (fleet data) — so every detection layer (P1–P6) is exercised. Deploy the reference stack as containerised microservices on a single South African region with multi-zone redundancy for the Reporting_Service and Ingestion_Gateway (the two components with the highest availability targets, R19.1), backed by object-storage lifecycle rules for imagery and the Kafka-compatible Event_Bus sized for the 250,000-Report tier. Keep each component independently deployable and horizontally scalable so national rollout is a matter of scaling partitions and adding Authority tenants, not re-architecting: the Geographic_Hierarchy, Road_Ownership_Map and dashboards are already modelled for national coverage, with pilot data populated only for the pilot Authorities. Hosting (SITA, a SANRAL environment, or a certified SA public-cloud region) remains an open question (Assumptions 19); the infrastructure-as-code definition and the data-residency policy checks make the choice a deployment-time decision rather than a design change.
