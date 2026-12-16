"""Celery tasks and Beat timers of the dashboard aggregation worker (Requirements 3.14, 8.6).

* ``refresh`` (every 60 s): rebuilds Campaigns whose status changed, refreshes Budget_Allocation
  figures, drains the pending-Incident queue and advances the last-updated time, so a change is
  in the Campaign_Metrics within about a minute, well inside 15 minutes.
* ``reconcile`` (hourly): compares the read tables with what they are derived from, rebuilds
  and alerts on any mismatch.
* ``deliver_alerts`` (every 60 s): retries delivery of reconciliation alerts.
* ``road_lengths`` (daily): re-measures the paved road length per Settlement_Area for the
  backlog density map (3.11).

Tasks hold no logic; concurrent runs are safe (per-Campaign advisory locks and ``SKIP LOCKED``
delivery).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import timedelta
from typing import Any

from celery import Celery, Task
from roadfix_common.audit import AuditLog
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_common.events import InMemoryStatusChangeBus
from roadfix_common.finance_events import InMemoryBudgetEventBus
from roadfix_common.work_order_events import InMemoryWorkOrderEventBus
from sqlalchemy.exc import OperationalError

from roadfix_dashboard_aggregation.consumer import DashboardEventConsumer
from roadfix_dashboard_aggregation.service import DashboardAggregationService

logger = logging.getLogger(__name__)

REFRESH_TASK = "roadfix.dashboard.refresh"
RECONCILE_TASK = "roadfix.dashboard.reconcile"
DELIVER_ALERTS_TASK = "roadfix.dashboard.deliver_alerts"
ROAD_LENGTHS_TASK = "roadfix.dashboard.road_lengths"
REFRESH_INTERVAL = timedelta(seconds=60)
RECONCILE_INTERVAL = timedelta(hours=1)
ROAD_LENGTHS_INTERVAL = timedelta(days=1)
BROKER_URL_ENV = "ROADFIX_CELERY_BROKER_URL"

_RETRY: dict[str, Any] = {
    "autoretry_for": (OperationalError,),
    "retry_backoff": True,
    "retry_backoff_max": 30,
    "max_retries": 3,
    "acks_late": True,
}


def _schedule(app: Celery, name: str, interval: timedelta) -> None:
    schedule = dict(app.conf.beat_schedule or {})
    seconds = interval.total_seconds()
    # A run older than its interval is superseded by the next one.
    schedule[name] = {"task": name, "schedule": seconds, "options": {"expires": seconds}}
    app.conf.beat_schedule = schedule


def _register(app: Celery, name: str, run: Callable[[], Any]) -> Task:
    @app.task(name=name, **_RETRY)
    def timer() -> dict[str, Any]:
        result = run()
        logger.info("%s: %s", name, result)
        return asdict(result)

    return timer


class DashboardTasks:
    """The dashboard aggregation timers registered on ``app`` and its Beat schedule."""

    def __init__(
        self,
        app: Celery,
        service: DashboardAggregationService,
        *,
        refresh_interval: timedelta = REFRESH_INTERVAL,
        reconcile_interval: timedelta = RECONCILE_INTERVAL,
    ) -> None:
        self.app = app
        self.service = service
        self.consumer = DashboardEventConsumer(service)
        self.refresh = _register(app, REFRESH_TASK, service.refresh)
        self.reconcile = _register(app, RECONCILE_TASK, service.reconcile)
        self.deliver_alerts = _register(app, DELIVER_ALERTS_TASK, service.deliver_alerts)
        self.road_lengths = _register(app, ROAD_LENGTHS_TASK, service.refresh_road_lengths)
        _schedule(app, REFRESH_TASK, refresh_interval)
        _schedule(app, RECONCILE_TASK, reconcile_interval)
        _schedule(app, DELIVER_ALERTS_TASK, refresh_interval)
        _schedule(app, ROAD_LENGTHS_TASK, ROAD_LENGTHS_INTERVAL)

    def subscribe(
        self,
        status_bus: InMemoryStatusChangeBus | None = None,
        work_order_bus: InMemoryWorkOrderEventBus | None = None,
        budget_bus: InMemoryBudgetEventBus | None = None,
    ) -> Callable[[], None]:
        """Attach the worker to in-process buses; returns the unsubscribe function."""
        return self.consumer.subscribe(status_bus, work_order_bus, budget_bus)


def create_worker_app(env: Mapping[str, str] | None = None) -> tuple[Celery, DashboardTasks]:
    """Celery app for the dashboard aggregation worker or Beat, configured from
    ``ROADFIX_DATABASE_URL`` and ``ROADFIX_CELERY_BROKER_URL``."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    app = Celery("roadfix-dashboard-aggregation", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, DashboardTasks(app, DashboardAggregationService(factory, AuditLog()))


__all__ = [
    "DELIVER_ALERTS_TASK",
    "RECONCILE_TASK",
    "REFRESH_TASK",
    "ROAD_LENGTHS_TASK",
    "DashboardTasks",
    "create_worker_app",
]
