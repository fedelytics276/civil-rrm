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

The database side is Alembic revision ``0017`` in ``db/migrations``.
"""

from roadfix_dashboard_aggregation.consumer import (
    TOPICS,
    ConsumeResult,
    DashboardEventConsumer,
    MessageOutcome,
    create_kafka_consumer,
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
    "TOPICS",
    "UNLOCATED_METRICS",
    "AggregateState",
    "ConsumeResult",
    "DashboardAggregationService",
    "DashboardEventConsumer",
    "DeliverySweepResult",
    "InMemoryReconciliationNotifier",
    "IncidentFact",
    "IncidentRefreshResult",
    "MessageOutcome",
    "ReconciliationAlert",
    "ReconciliationNotifier",
    "ReconciliationResult",
    "RefreshSweepResult",
    "add_metrics",
    "create_kafka_consumer",
    "fact_contribution",
    "sum_metrics",
]
