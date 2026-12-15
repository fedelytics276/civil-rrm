"""Celery tasks and Beat timers of the Campaign_Manager (Requirements 2.5, 2.8, 2.9).

* ``advance_campaigns`` (every 60 s): sets "active" once 00:00:00 SAST on the start date is
  reached and "closed" once 23:59:59 SAST on the end date has passed, freezing the Campaign
  Incidents, so each transition lands well within the 15 minutes of 2.8 and 2.9.
* ``deliver_notifications`` (every 60 s): delivers the creation notices still pending to the
  Roads_Managers of the Authorities owning Road_Segments in scope (2.5).

Tasks hold no logic; concurrent runs are safe (the Campaign row lock and ``SKIP LOCKED`` delivery).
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
from sqlalchemy.exc import OperationalError

from roadfix_campaigns.service import CampaignService

logger = logging.getLogger(__name__)

ADVANCE_CAMPAIGNS_TASK = "roadfix.campaigns.advance_campaigns"
DELIVER_NOTIFICATIONS_TASK = "roadfix.campaigns.deliver_notifications"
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


class CampaignTasks:
    """The Campaign_Manager timers registered on ``app`` and its Beat schedule."""

    def __init__(self, app: Celery, service: CampaignService, *, interval: timedelta = TIMER_INTERVAL) -> None:
        self.app = app
        self.service = service
        self.advance = _register(app, ADVANCE_CAMPAIGNS_TASK, service.advance_campaigns)
        self.deliver = _register(app, DELIVER_NOTIFICATIONS_TASK, service.deliver_notifications)
        _schedule(app, ADVANCE_CAMPAIGNS_TASK, interval)
        _schedule(app, DELIVER_NOTIFICATIONS_TASK, interval)


def create_worker_app(env: Mapping[str, str] | None = None) -> tuple[Celery, CampaignTasks]:
    """Celery app for the Campaign worker or Beat, configured from ``ROADFIX_DATABASE_URL`` and
    ``ROADFIX_CELERY_BROKER_URL``."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    app = Celery("roadfix-campaigns", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, CampaignTasks(app, CampaignService(factory, AccessControl(factory, AuditLog())))


__all__ = [
    "ADVANCE_CAMPAIGNS_TASK",
    "DELIVER_NOTIFICATIONS_TASK",
    "CampaignTasks",
    "create_worker_app",
]
