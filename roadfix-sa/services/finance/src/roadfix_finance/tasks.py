"""Celery tasks and Beat timers of the Finance_Module (Requirements 12.4, 12.5, 12.7, 12.8).

* ``record_closed_work_orders`` (every 60 s): records the Spend of each closed Work_Order not
  recorded yet, in case a ``WorkOrderClosed`` event was lost, so Spend is shown well within the
  15 minutes of 12.5.
* ``deliver_notifications`` (every 60 s): delivers the 90% budget and "no budget recorded"
  alerts still pending to the Roads_Manager and the War_Room (12.7, 12.8).

:meth:`FinanceTasks.subscribe` connects :meth:`FinanceService.on_work_order_closed` to the
Work_Order event bus. Tasks hold no logic; concurrent runs are safe (the Authority row lock,
the ``finance_work_order`` key and ``SKIP LOCKED`` delivery).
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
from roadfix_common.auth import AccessControl
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_common.work_order_events import InMemoryWorkOrderEventBus
from sqlalchemy.exc import OperationalError

from roadfix_finance.service import FinanceService

logger = logging.getLogger(__name__)

RECORD_CLOSED_WORK_ORDERS_TASK = "roadfix.finance.record_closed_work_orders"
DELIVER_NOTIFICATIONS_TASK = "roadfix.finance.deliver_notifications"
TIMER_INTERVAL = timedelta(seconds=60)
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
    def timer() -> dict[str, int]:
        result = run()
        logger.info("%s: %s", name, result)
        return asdict(result)

    return timer


class FinanceTasks:
    """The Finance_Module timers registered on ``app`` and its Beat schedule."""

    def __init__(self, app: Celery, service: FinanceService, *, interval: timedelta = TIMER_INTERVAL) -> None:
        self.app = app
        self.service = service
        self.record_closed = _register(app, RECORD_CLOSED_WORK_ORDERS_TASK, service.record_closed_work_orders)
        self.deliver = _register(app, DELIVER_NOTIFICATIONS_TASK, service.deliver_notifications)
        _schedule(app, RECORD_CLOSED_WORK_ORDERS_TASK, interval)
        _schedule(app, DELIVER_NOTIFICATIONS_TASK, interval)

    def subscribe(self, bus: InMemoryWorkOrderEventBus) -> Callable[[], None]:
        """Subscribe :meth:`FinanceService.on_work_order_closed` to ``bus``; returns the unsubscribe function."""
        return bus.subscribe(self.service.on_work_order_closed)


def create_worker_app(env: Mapping[str, str] | None = None) -> tuple[Celery, FinanceTasks]:
    """Celery app for the Finance worker or Beat, configured from ``ROADFIX_DATABASE_URL`` and
    ``ROADFIX_CELERY_BROKER_URL``."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    app = Celery("roadfix-finance", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, FinanceTasks(app, FinanceService(factory, AccessControl(factory, AuditLog())))


__all__ = [
    "DELIVER_NOTIFICATIONS_TASK",
    "RECORD_CLOSED_WORK_ORDERS_TASK",
    "FinanceTasks",
    "create_worker_app",
]
