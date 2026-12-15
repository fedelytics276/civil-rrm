"""Celery Beat timer and status-change subscriber of the Risk_Engine (Requirements 9.1, 9.4).

``recalculate_stale`` runs every 60 s and recalculates every Incident whose Risk_Score inputs
or weights changed, so each recalculation lands well within the 15 minutes of Requirements 9.1
and 9.4; the constructor refuses an interval of 15 minutes or more. :meth:`RiskTasks.subscribe`
connects :meth:`RiskEngine.on_status_changed` to the status-change bus so a verified Incident is
usually scored at once. Tasks hold no logic; concurrent runs are safe because rows are locked
``FOR UPDATE SKIP LOCKED``. For tests, set ``task_always_eager``.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import timedelta
from typing import Any

from celery import Celery
from roadfix_common.audit import AuditLog
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_common.events import InMemoryStatusChangeBus
from sqlalchemy.exc import OperationalError

from roadfix_risk.service import RECALCULATION_DEADLINE, RiskEngine

logger = logging.getLogger(__name__)

RECALCULATE_STALE_TASK = "roadfix.risk.recalculate_stale"
TIMER_INTERVAL = timedelta(seconds=60)
BROKER_URL_ENV = "ROADFIX_CELERY_BROKER_URL"

_RETRY: dict[str, Any] = {
    "autoretry_for": (OperationalError,),
    "retry_backoff": True,
    "retry_backoff_max": 30,
    "max_retries": 3,
    "acks_late": True,
}


class RiskTasks:
    """The Risk_Engine timer registered on ``app`` and its Beat schedule."""

    def __init__(self, app: Celery, engine: RiskEngine, *, interval: timedelta = TIMER_INTERVAL) -> None:
        if interval >= RECALCULATION_DEADLINE:
            raise ValueError("the Risk_Engine timer must run more often than the 15-minute target")
        self.app = app
        self.engine = engine

        @app.task(name=RECALCULATE_STALE_TASK, **_RETRY)
        def recalculate_stale() -> dict[str, int]:
            result = engine.recalculate_stale()
            logger.info("%s: %s", RECALCULATE_STALE_TASK, result)
            return asdict(result)

        self.recalculate_stale = recalculate_stale
        seconds = interval.total_seconds()
        schedule = dict(app.conf.beat_schedule or {})
        # A run older than its interval is superseded by the next one.
        schedule[RECALCULATE_STALE_TASK] = {
            "task": RECALCULATE_STALE_TASK,
            "schedule": seconds,
            "options": {"expires": seconds},
        }
        app.conf.beat_schedule = schedule

    def subscribe(self, bus: InMemoryStatusChangeBus) -> Callable[[], None]:
        """Subscribe the engine's status-change handler to ``bus``; returns the unsubscribe function."""
        return bus.subscribe(self.engine.on_status_changed)


def create_worker_app(env: Mapping[str, str] | None = None) -> tuple[Celery, RiskTasks]:
    """Celery app for a worker or Beat process, configured from ``ROADFIX_DATABASE_URL`` and
    ``ROADFIX_CELERY_BROKER_URL``."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    app = Celery("roadfix-risk", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, RiskTasks(app, RiskEngine(factory, AuditLog()))


__all__ = ["RECALCULATE_STALE_TASK", "TIMER_INTERVAL", "RiskTasks", "create_worker_app"]
