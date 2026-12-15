"""Celery tasks and Beat timers of the QA_Service (Requirements 11.1, 11.2, 11.6, 11.7, 23.4).

* ``process_closed_work_orders`` (every 60 s): processes each closed Work_Order the QA_Service
  has not processed, in case a ``WorkOrderClosed`` event was lost (11.1, 11.2).
* ``mark_overdue_inspections`` (every 60 s): marks inspections overdue after 10 working days and
  delivers the Roads_Manager notifications still pending (11.6).
* ``link_unchecked_incidents`` (every 60 s): warranty rework linkage of new Incidents whose
  ``on_incident_created`` call was lost (11.7).
* ``select_repair_audits`` (hourly): repair audit decisions at 6 and 12 months (23.4).
* ``link_warranty_rework``: queued by :meth:`WarrantyReworkTasks.enqueue_check` after a new
  Incident commits (the Dedup_Service intake worker registers it, see ``roadfix_dedup.tasks``).

:meth:`QATasks.subscribe` connects :meth:`QAService.on_work_order_closed` to the Work_Order event
bus. Tasks hold no logic; concurrent runs are safe (row locks and idempotent processing).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import timedelta
from typing import Any
from uuid import UUID

from celery import Celery, Task
from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_common.work_order_events import InMemoryWorkOrderEventBus
from sqlalchemy.exc import OperationalError

from roadfix_qa.service import QAService
from roadfix_qa.warranty import WarrantyService

logger = logging.getLogger(__name__)

PROCESS_CLOSED_WORK_ORDERS_TASK = "roadfix.qa.process_closed_work_orders"
MARK_OVERDUE_INSPECTIONS_TASK = "roadfix.qa.mark_overdue_inspections"
LINK_UNCHECKED_INCIDENTS_TASK = "roadfix.qa.link_unchecked_incidents"
SELECT_REPAIR_AUDITS_TASK = "roadfix.qa.select_repair_audits"
LINK_WARRANTY_REWORK_TASK = "roadfix.qa.link_warranty_rework"
TIMER_INTERVAL = timedelta(seconds=60)
REPAIR_AUDIT_INTERVAL = timedelta(hours=1)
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


class WarrantyReworkTasks:
    """Warranty rework linkage of new Incidents (11.7): the queued check and its Beat sweep."""

    def __init__(self, app: Celery, warranty: WarrantyService, *, interval: timedelta = TIMER_INTERVAL) -> None:
        self.app = app
        self.warranty = warranty

        @app.task(name=LINK_WARRANTY_REWORK_TASK, **_RETRY)
        def link_warranty_rework(incident_id: str) -> str | None:
            link = warranty.link_new_incident(UUID(incident_id))
            return None if link is None else str(link.rework_id)

        self.link: Task = link_warranty_rework
        self.sweep = _register(app, LINK_UNCHECKED_INCIDENTS_TASK, warranty.link_unchecked_incidents)
        _schedule(app, LINK_UNCHECKED_INCIDENTS_TASK, interval)

    def enqueue_check(self, incident_id: UUID) -> bool:
        """``on_incident_created`` hook: queue the check; the sweep catches a lost message."""
        try:
            self.link.apply_async(args=[str(incident_id)])
        except Exception:
            logger.warning("could not enqueue the warranty check of Incident %s; the sweep will", incident_id, exc_info=True)
            return False
        return True


class QATasks:
    """The QA_Service timers registered on ``app`` and its Beat schedule."""

    def __init__(
        self,
        app: Celery,
        service: QAService,
        warranty: WarrantyService,
        *,
        interval: timedelta = TIMER_INTERVAL,
        repair_audit_interval: timedelta = REPAIR_AUDIT_INTERVAL,
    ) -> None:
        self.app = app
        self.service = service
        self.warranty = warranty
        self.process_closed = _register(app, PROCESS_CLOSED_WORK_ORDERS_TASK, service.process_closed_work_orders)
        self.mark_overdue = _register(app, MARK_OVERDUE_INSPECTIONS_TASK, service.mark_overdue_inspections)
        self.select_audits = _register(app, SELECT_REPAIR_AUDITS_TASK, warranty.select_repair_audits)
        _schedule(app, PROCESS_CLOSED_WORK_ORDERS_TASK, interval)
        _schedule(app, MARK_OVERDUE_INSPECTIONS_TASK, interval)
        _schedule(app, SELECT_REPAIR_AUDITS_TASK, repair_audit_interval)

    def subscribe(self, bus: InMemoryWorkOrderEventBus) -> Callable[[], None]:
        """Subscribe :meth:`QAService.on_work_order_closed` to ``bus``; returns the unsubscribe function."""
        return bus.subscribe(self.service.on_work_order_closed)


def create_worker_app(env: Mapping[str, str] | None = None) -> tuple[Celery, QATasks]:
    """Celery app for the QA worker or Beat, configured from ``ROADFIX_DATABASE_URL`` and
    ``ROADFIX_CELERY_BROKER_URL``."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    access = AccessControl(factory, AuditLog())
    app = Celery("roadfix-qa", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, QATasks(app, QAService(factory, access), WarrantyService(factory, access))


__all__ = [
    "LINK_UNCHECKED_INCIDENTS_TASK",
    "LINK_WARRANTY_REWORK_TASK",
    "MARK_OVERDUE_INSPECTIONS_TASK",
    "PROCESS_CLOSED_WORK_ORDERS_TASK",
    "SELECT_REPAIR_AUDITS_TASK",
    "QATasks",
    "WarrantyReworkTasks",
    "create_worker_app",
]
