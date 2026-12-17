"""Dashboard aggregation worker (design: CQRS for dashboards, Roll-up aggregation model;
Requirements 1.6, 3.9, 3.14, 8.6).

* :mod:`~roadfix_dashboard_aggregation.metrics`: the additive Campaign_Metrics of a Campaign
  Incident fact, in Python and as SQL.
* :mod:`~roadfix_dashboard_aggregation.queries`: where the read tables come from (the Campaign
  Incident rule, frozen Campaign Incidents, the unlocated bucket, Budget_Allocation splits).
* :mod:`~roadfix_dashboard_aggregation.service`: incremental refresh, rebuilds, the Beat sweep,
  reconciliation with alerts, and reads for the metrics API.
* :mod:`~roadfix_dashboard_aggregation.consumer` and :mod:`~roadfix_dashboard_aggregation.tasks`:
  the Event_Bus consumer and the Celery Beat timers.
* :mod:`~roadfix_dashboard_aggregation.road_length`: paved road length per Settlement_Area for
  the backlog density map.
* The metrics API ``GET /campaigns/{id}/metrics`` (Requirements 3.1-3.17, 8.6):
  :mod:`~roadfix_dashboard_aggregation.drilldown` (pure: derived metrics, targets, map bands,
  CSV), :mod:`~roadfix_dashboard_aggregation.metrics_service` (closure roll-ups, filters,
  jurisdiction, SLA breach list) and :mod:`~roadfix_dashboard_aggregation.api` (endpoints).

* The Authority_Dashboard ``GET /authorities/{id}/dashboard`` (Requirements 8.6, 11.6, 15):
  :mod:`~roadfix_dashboard_aggregation.authority_dashboard`.

The database side is Alembic revisions ``0017`` and ``0018`` in ``db/migrations``.
"""

from roadfix_dashboard_aggregation.api import create_authority_dashboard_router, create_metrics_router
from roadfix_dashboard_aggregation.authority_dashboard import (
    AuthorityDashboardService,
    AuthorityDashboardView,
    AuthorityNotFound,
    AuthorityOption,
)
from roadfix_dashboard_aggregation.consumer import (
    TOPICS,
    ConsumeResult,
    DashboardEventConsumer,
    MessageOutcome,
    create_kafka_consumer,
)
from roadfix_dashboard_aggregation.drilldown import (
    NO_DATA,
    NO_TARGET,
    CampaignMetricsView,
    MetricsFilters,
    SlaBreach,
    TargetResult,
    UnitMetrics,
    UnitView,
    unit_metrics,
)
from roadfix_dashboard_aggregation.metrics import (
    FACT_METRICS,
    LEAF_METRICS,
    UNLOCATED_METRICS,
    IncidentFact,
    add_metrics,
    fact_contribution,
    sum_metrics,
)
from roadfix_dashboard_aggregation.metrics_service import (
    CampaignMetricsService,
    CampaignNotStarted,
    GeographicUnitNotFound,
    MetricsUnavailable,
)
from roadfix_dashboard_aggregation.road_length import RoadLengthRefreshResult
from roadfix_dashboard_aggregation.service import (
    DASHBOARD_ACTOR,
    AggregateState,
    DashboardAggregationService,
    DeliverySweepResult,
    IncidentRefreshResult,
    InMemoryReconciliationNotifier,
    ReconciliationAlert,
    ReconciliationNotifier,
    ReconciliationResult,
    RefreshSweepResult,
)

__all__ = [
    "DASHBOARD_ACTOR",
    "FACT_METRICS",
    "LEAF_METRICS",
    "NO_DATA",
    "NO_TARGET",
    "TOPICS",
    "UNLOCATED_METRICS",
    "AggregateState",
    "AuthorityDashboardService",
    "AuthorityDashboardView",
    "AuthorityNotFound",
    "AuthorityOption",
    "CampaignMetricsService",
    "CampaignMetricsView",
    "CampaignNotStarted",
    "ConsumeResult",
    "DashboardAggregationService",
    "DashboardEventConsumer",
    "DeliverySweepResult",
    "GeographicUnitNotFound",
    "InMemoryReconciliationNotifier",
    "IncidentFact",
    "IncidentRefreshResult",
    "MessageOutcome",
    "MetricsFilters",
    "MetricsUnavailable",
    "ReconciliationAlert",
    "ReconciliationNotifier",
    "ReconciliationResult",
    "RefreshSweepResult",
    "RoadLengthRefreshResult",
    "SlaBreach",
    "TargetResult",
    "UnitMetrics",
    "UnitView",
    "add_metrics",
    "create_authority_dashboard_router",
    "create_kafka_consumer",
    "create_metrics_router",
    "fact_contribution",
    "sum_metrics",
    "unit_metrics",
]
