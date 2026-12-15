"""Celery Beat timers of the Escalation_Service (Requirements 6.10, 8.2-8.5, 8.7).

Each timer runs every 60 s, so every escalation, SLA_Breach mark and notification lands within
the 15-minute targets of Requirement 8; the constructor refuses an interval of 15 minutes or
more. The timers read "now" from the service's injectable clock.

* ``escalate_unacknowledged``: cancels superseded assignments' pending notifications (8.7), then
  escalates unacknowledged assignments to the Roads_Manager, head of department and War_Room
  escalation queue (8.2-8.4).
* ``mark_sla_breaches``: marks the SLA_Breach of unrepaired Incidents past their repair SLA (8.5).
* ``escalate_disputes``: escalates open ownership disputes after 5 working days (6.10).
* ``deliver_escalation_notifications``: delivers every outbox notification still pending.

:meth:`EscalationTasks.subscribe` connects :meth:`EscalationService.on_status_changed` to the
status-change bus (late repairs and reassignments). Tasks hold no logic; concurrent runs are
safe because rows are locked ``FOR UPDATE SKIP LOCKED``. For tests, set ``task_always_eager``.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import timedelta
from typing import Any

from celery import Celery, Task
from sqlalchemy.exc import OperationalError

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_common.events import InMemoryStatusChangeBus
from roadfix_escalation.service import NOTIFICATION_DEADLINE, EscalationNotifier, EscalationService

logger = logging.getLogger(__name__)

ESCALATE_UNACKNOWLEDGED_TASK = "roadfix.escalation.escalate_unacknowledged"
MARK_SLA_BREACHES_TASK = "roadfix.escalation.mark_sla_breaches"
ESCALATE_DISPUTES_TASK = "roadfix.escalation.escalate_disputes"
DELIVER_ESCALATION_NOTIFICATIONS_TASK = "roadfix.escalation.deliver_escalation_notifications"

TIMER_INTERVAL = timedelta(seconds=60)

BROKER_URL_ENV = "ROADFIX_CELERY_BROKER_URL"

_RETRY: dict[str, Any] = {
    "autoretry_for": (OperationalError,),
    "retry_backoff": True,
    "retry_backoff_max": 30,
    "max_retries": 3,
    "acks_late": True,
}


class EscalationTasks:
    """The Escalation_Service timers registered on ``app`` and its Beat schedule."""

    def __init__(self, app: Celery, service: EscalationService, *, interval: timedelta = TIMER_INTERVAL) -> None:
        if interval >= NOTIFICATION_DEADLINE:
            raise ValueError("the escalation timers must run more often than the 15-minute target")
        self.app = app
        self.service = service

        def register(name: str, run: Callable[[], Any]) -> Task:
            @app.task(name=name, **_RETRY)
            def timer() -> dict[str, int]:
                result = run()
                logger.info("%s: %s", name, result)
                return asdict(result)

            return timer

        self.escalate_unacknowledged = register(ESCALATE_UNACKNOWLEDGED_TASK, service.escalate_unacknowledged)
        self.mark_sla_breaches = register(MARK_SLA_BREACHES_TASK, service.mark_sla_breaches)
        self.escalate_disputes = register(ESCALATE_DISPUTES_TASK, service.escalate_disputes)
        self.deliver_notifications = register(DELIVER_ESCALATION_NOTIFICATIONS_TASK, service.deliver_notifications)

        seconds = interval.total_seconds()
        schedule = dict(app.conf.beat_schedule or {})
        for name in (
            ESCALATE_UNACKNOWLEDGED_TASK,
            MARK_SLA_BREACHES_TASK,
            ESCALATE_DISPUTES_TASK,
            DELIVER_ESCALATION_NOTIFICATIONS_TASK,
        ):
            # A run older than its interval is superseded by the next one.
            schedule[name] = {"task": name, "schedule": seconds, "options": {"expires": seconds}}
        app.conf.beat_schedule = schedule

    def subscribe(self, bus: InMemoryStatusChangeBus) -> Callable[[], None]:
        """Subscribe the service's status-change handler to ``bus``; returns the unsubscribe function."""
        return bus.subscribe(self.service.on_status_changed)


def create_worker_app(
    env: Mapping[str, str] | None = None, *, notifier: EscalationNotifier | None = None
) -> tuple[Celery, EscalationTasks]:
    """Celery app for a worker or Beat process, configured from ``ROADFIX_DATABASE_URL`` and
    ``ROADFIX_CELERY_BROKER_URL``. ``notifier`` delivers escalation notifications (the
    Notification_Service once task 14.3 provides it)."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    service = EscalationService(factory, AccessControl(factory, AuditLog()), notifier=notifier)
    app = Celery("roadfix-escalation", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, EscalationTasks(app, service)


__all__ = [
    "DELIVER_ESCALATION_NOTIFICATIONS_TASK",
    "ESCALATE_DISPUTES_TASK",
    "ESCALATE_UNACKNOWLEDGED_TASK",
    "MARK_SLA_BREACHES_TASK",
    "TIMER_INTERVAL",
    "EscalationTasks",
    "create_worker_app",
]
