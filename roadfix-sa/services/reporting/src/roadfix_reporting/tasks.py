"""Celery tasks that hand Reports from the intake queue to the Dedup_Service (Requirements 19.3-19.5).

* ``dispatch_report_intake`` runs :meth:`IntakeDispatcher.dispatch`. Celery Beat runs it every
  :data:`DISPATCH_INTERVAL` (well inside the 5-minute tier-1 target), and
  :meth:`IntakeTasks.notify_received` also queues it straight after a Report commits.
* A lost message costs nothing: the queue lives in PostgreSQL, so the next run picks the
  Report up. Several workers may run at once (rows are claimed with ``SKIP LOCKED``).

The Dedup_Service plugs in as the :data:`~roadfix_reporting.intake.HandoffHandler` passed to
:func:`create_worker_app`. For tests, set ``task_always_eager`` on the app.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import asdict
from datetime import timedelta
from typing import Any
from uuid import UUID

from celery import Celery, Task
from sqlalchemy.exc import OperationalError

from roadfix_common.clock import SystemClock
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_reporting.intake import TIER_1_HANDOFF, HandoffHandler, IntakeDispatcher

logger = logging.getLogger(__name__)

DISPATCH_INTAKE_TASK = "roadfix.reporting.dispatch_report_intake"
DISPATCH_INTERVAL = timedelta(seconds=10)
DEFAULT_DISPATCH_BATCH = 500
BROKER_URL_ENV = "ROADFIX_CELERY_BROKER_URL"

_RETRY: dict[str, Any] = {
    "autoretry_for": (OperationalError,),
    "retry_backoff": True,
    "retry_backoff_max": 10,
    "max_retries": 3,
    "acks_late": True,
}


class IntakeTasks:
    def __init__(
        self,
        app: Celery,
        dispatcher: IntakeDispatcher,
        *,
        interval: timedelta = DISPATCH_INTERVAL,
        batch_size: int = DEFAULT_DISPATCH_BATCH,
    ) -> None:
        if interval >= TIER_1_HANDOFF:
            raise ValueError("the intake dispatch must run more often than the tier-1 hand-off target")
        self.app = app
        self.dispatcher = dispatcher

        @app.task(name=DISPATCH_INTAKE_TASK, **_RETRY)
        def dispatch_report_intake(limit: int = batch_size) -> dict[str, int]:
            return asdict(dispatcher.dispatch(limit))

        self.dispatch: Task = dispatch_report_intake
        schedule = dict(app.conf.beat_schedule or {})
        schedule[DISPATCH_INTAKE_TASK] = {
            "task": DISPATCH_INTAKE_TASK,
            "schedule": interval.total_seconds(),
            "options": {"expires": interval.total_seconds()},
        }
        app.conf.beat_schedule = schedule

    def notify_received(self, report_id: UUID) -> bool:
        """``ReportingService`` ``on_received`` hook: dispatch now rather than at the next Beat run.

        Returns ``False`` if the message could not be sent; the Report is still handed off by
        the next scheduled run.
        """
        try:
            self.dispatch.apply_async()
        except Exception:
            logger.warning("could not queue intake dispatch after Report %s; Beat will", report_id, exc_info=True)
            return False
        return True


def create_worker_app(handler: HandoffHandler, env: Mapping[str, str] | None = None) -> tuple[Celery, IntakeTasks]:
    """Celery app for an intake worker or Beat process, configured from ``ROADFIX_DATABASE_URL``
    and ``ROADFIX_CELERY_BROKER_URL``; ``handler`` is the Dedup_Service hand-off."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    app = Celery("roadfix-report-intake", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, IntakeTasks(app, IntakeDispatcher(factory, handler, clock=SystemClock()))
