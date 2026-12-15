"""Celery tasks for the Routing_Engine (Requirement 6.2: routed within 5 minutes of verification).

How the 5-minute target is met:

* **On the event.** :meth:`RoutingTasks.on_status_changed` subscribes to the status-change
  publisher (see :meth:`RoutingTasks.subscribe`) and enqueues ``route_incident`` for each
  ``verified`` event; the task routes the Incident straight away.
* **Without the event.** Events are published after commit and can be lost (process stop,
  broker down). The ``route_pending_incidents`` Beat sweep runs every 60 s and routes every
  ``verified`` Incident with no ``routed_at``, so the target holds without the message. The
  same sweep re-routes Incidents queued as ``routing blocked`` once their Authority has saved
  both mandatory SLA values (18.7).

**Ownership dispute notifications (Requirement 6.6: War_Room notified within 15 minutes).**
:class:`DisputeTasks` registers the ``deliver_dispute_notifications`` Beat sweep (every 60 s),
which delivers every notification still pending in the dispute outbox; the service already
tries each one right after commit.

Tasks hold no logic: they call :class:`~roadfix_routing.RoutingService` and
:class:`~roadfix_routing.disputes.DisputeService`. Concurrent runs are
safe (rows are locked ``FOR UPDATE SKIP LOCKED`` and routing is idempotent on ``routed_at``).
For tests, set ``task_always_eager`` on the app.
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
from sqlalchemy.exc import OperationalError

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_common.domain import IncidentStatus
from roadfix_common.events import IncidentStatusChanged, InMemoryStatusChangeBus, StatusChangePublisher
from roadfix_routing.disputes import WAR_ROOM_NOTIFICATION_DEADLINE, DisputeNotifier, DisputeService
from roadfix_routing.service import RoutingService

logger = logging.getLogger(__name__)

ROUTE_INCIDENT_TASK = "roadfix.routing.route_incident"
ROUTE_PENDING_TASK = "roadfix.routing.route_pending_incidents"
DELIVER_DISPUTE_NOTIFICATIONS_TASK = "roadfix.routing.deliver_dispute_notifications"

ROUTING_DEADLINE = timedelta(minutes=5)
"""Requirement 6.2: a verified Incident is routed within 5 minutes of verification."""
PENDING_SWEEP_INTERVAL = timedelta(seconds=60)
NOTIFICATION_SWEEP_INTERVAL = timedelta(seconds=60)

BROKER_URL_ENV = "ROADFIX_CELERY_BROKER_URL"

_RETRY: dict[str, Any] = {
    "autoretry_for": (OperationalError,),
    "retry_backoff": True,
    "retry_backoff_max": 30,
    "max_retries": 3,
    "acks_late": True,
}


class RoutingTasks:
    """The routing tasks registered on ``app``, plus the status-change subscriber."""

    def __init__(
        self,
        app: Celery,
        service: RoutingService,
        *,
        pending_sweep_interval: timedelta = PENDING_SWEEP_INTERVAL,
    ) -> None:
        if pending_sweep_interval >= ROUTING_DEADLINE:
            raise ValueError("the pending sweep must run more often than the 5-minute routing target")
        self.app = app
        self.service = service

        @app.task(name=ROUTE_INCIDENT_TASK, **_RETRY)
        def route_incident(incident_id: str) -> dict[str, Any] | None:
            outcome = service.route_incident(UUID(incident_id))
            if outcome is None:
                return None
            return {
                "incident_id": str(outcome.incident_id),
                "authority_id": outcome.authority_id,
                "triage_reason": None if outcome.triage_reason is None else outcome.triage_reason.value,
            }

        @app.task(name=ROUTE_PENDING_TASK, **_RETRY)
        def route_pending_incidents() -> dict[str, int]:
            result = service.route_pending()
            logger.info("routing sweep: %s", result)
            return asdict(result)

        self.route_incident: Task = route_incident
        self.route_pending: Task = route_pending_incidents

        schedule = dict(app.conf.beat_schedule or {})
        schedule[ROUTE_PENDING_TASK] = {
            "task": ROUTE_PENDING_TASK,
            "schedule": pending_sweep_interval.total_seconds(),
            # A sweep older than its interval is superseded by the next one.
            "options": {"expires": pending_sweep_interval.total_seconds()},
        }
        app.conf.beat_schedule = schedule

    def on_status_changed(self, event: IncidentStatusChanged) -> bool:
        """Status-change subscriber: queue routing of a newly ``verified`` Incident.

        Returns ``False`` if nothing was queued (another status, or the message could not be
        sent; the pending sweep then routes the Incident within the target).
        """
        if event.new_status is not IncidentStatus.VERIFIED:
            return False
        try:
            self.route_incident.apply_async(args=[str(event.incident_id)])
        except Exception:
            logger.warning(
                "could not enqueue routing of Incident %s; the pending sweep will", event.incident_id, exc_info=True
            )
            return False
        return True

    def subscribe(self, bus: InMemoryStatusChangeBus) -> Callable[[], None]:
        """Subscribe :meth:`on_status_changed` to ``bus``; returns the unsubscribe function."""
        return bus.subscribe(self.on_status_changed)


class DisputeTasks:
    """The ownership dispute notification sweep registered on ``app``."""

    def __init__(
        self,
        app: Celery,
        service: DisputeService,
        *,
        sweep_interval: timedelta = NOTIFICATION_SWEEP_INTERVAL,
    ) -> None:
        if sweep_interval >= WAR_ROOM_NOTIFICATION_DEADLINE:
            raise ValueError("the notification sweep must run more often than the 15-minute War_Room target")
        self.app = app
        self.service = service

        @app.task(name=DELIVER_DISPUTE_NOTIFICATIONS_TASK, **_RETRY)
        def deliver_dispute_notifications() -> dict[str, int]:
            result = service.deliver_notifications()
            logger.info("dispute notification sweep: %s", result)
            return asdict(result)

        self.deliver_notifications: Task = deliver_dispute_notifications

        schedule = dict(app.conf.beat_schedule or {})
        schedule[DELIVER_DISPUTE_NOTIFICATIONS_TASK] = {
            "task": DELIVER_DISPUTE_NOTIFICATIONS_TASK,
            "schedule": sweep_interval.total_seconds(),
            "options": {"expires": sweep_interval.total_seconds()},
        }
        app.conf.beat_schedule = schedule


def create_worker_app(
    env: Mapping[str, str] | None = None,
    *,
    publisher: StatusChangePublisher | None = None,
    notifier: DisputeNotifier | None = None,
) -> tuple[Celery, RoutingTasks, DisputeTasks]:
    """Celery app for a worker or Beat process, configured from ``ROADFIX_DATABASE_URL`` and
    ``ROADFIX_CELERY_BROKER_URL`` (the Redis broker). ``publisher`` receives the ``assigned``
    status changes (the Event_Bus once task 17.1 provides it); ``notifier`` delivers ownership
    dispute notifications (the Notification_Service once task 14.3 provides it)."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    access = AccessControl(factory, AuditLog())
    service = RoutingService(factory, access, publisher=publisher)
    disputes = DisputeService(factory, access, notifier=notifier, publisher=publisher)
    app = Celery("roadfix-routing", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, RoutingTasks(app, service), DisputeTasks(app, disputes)


__all__ = [
    "DELIVER_DISPUTE_NOTIFICATIONS_TASK",
    "NOTIFICATION_SWEEP_INTERVAL",
    "PENDING_SWEEP_INTERVAL",
    "ROUTE_INCIDENT_TASK",
    "ROUTE_PENDING_TASK",
    "ROUTING_DEADLINE",
    "DisputeTasks",
    "RoutingTasks",
    "create_worker_app",
]
