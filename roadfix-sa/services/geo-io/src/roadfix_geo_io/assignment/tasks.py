"""Celery tasks for Incident geographic assignment (Requirements 1.4, 1.8).

Timing targets and how they are met:

* **Within 60 s of creation (1.4).** The creating service calls
  :meth:`AssignmentTasks.enqueue_assignment` after the Incident commits; the
  ``assign_incident_geography`` task places it. If the message is lost (broker down, worker
  crash before ack), the ``assign_pending_incidents`` Beat sweep runs every 30 s and assigns
  every Incident still pending, so the target holds without the message.
* **Within 24 h of a boundary load (1.8).** :meth:`AssignmentTasks.on_boundaries_loaded` is the
  ``GeoExchangeService`` hook and enqueues ``reassign_open_incidents`` straight after the load
  commits. The hook runs after the commit and a failure there is only logged, so the same task
  also runs hourly from Celery Beat. It finds stale Incidents from the boundary version stored
  on each Incident, not from the hook's event, so a missed hook is caught up on the next run.

Tasks hold no logic: they call :class:`~roadfix_geo_io.assignment.GeographicAssignmentService`.
Concurrent runs are safe (rows are taken with ``FOR UPDATE SKIP LOCKED`` and the first
assignment is idempotent). For tests, set ``task_always_eager`` on the app.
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

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_geo_io.assignment.service import GeographicAssignmentService
from roadfix_geo_io.importer import BoundariesLoaded

logger = logging.getLogger(__name__)

ASSIGN_INCIDENT_TASK = "roadfix.geo.assign_incident_geography"
ASSIGN_PENDING_TASK = "roadfix.geo.assign_pending_incidents"
REASSIGN_OPEN_TASK = "roadfix.geo.reassign_open_incidents"

ASSIGNMENT_DEADLINE = timedelta(seconds=60)
"""Requirement 1.4: a new Incident is assigned within 60 s of creation."""
REASSIGNMENT_DEADLINE = timedelta(hours=24)
"""Requirement 1.8: open Incidents are re-assigned within 24 h of a boundary load."""
PENDING_SWEEP_INTERVAL = timedelta(seconds=30)
REASSIGN_SWEEP_INTERVAL = timedelta(hours=1)

BROKER_URL_ENV = "ROADFIX_CELERY_BROKER_URL"

# Transient database failures are retried; anything else fails the run and is picked up by the
# next sweep.
_RETRY: dict[str, Any] = {
    "autoretry_for": (OperationalError,),
    "retry_backoff": True,
    "retry_backoff_max": 10,
    "max_retries": 3,
    "acks_late": True,
}


class AssignmentTasks:
    """The assignment tasks registered on ``app``, plus the calls other services make."""

    def __init__(
        self,
        app: Celery,
        service: GeographicAssignmentService,
        *,
        pending_sweep_interval: timedelta = PENDING_SWEEP_INTERVAL,
        reassign_sweep_interval: timedelta = REASSIGN_SWEEP_INTERVAL,
    ) -> None:
        if pending_sweep_interval >= ASSIGNMENT_DEADLINE:
            raise ValueError("the pending sweep must run more often than the 60 s assignment target")
        if reassign_sweep_interval >= REASSIGNMENT_DEADLINE:
            raise ValueError("the re-assignment sweep must run more often than the 24 h target")
        self.app = app
        self.service = service

        @app.task(name=ASSIGN_INCIDENT_TASK, **_RETRY)
        def assign_incident_geography(incident_id: str) -> dict[str, Any] | None:
            outcome = service.assign_incident(UUID(incident_id))
            if outcome is None:
                return None
            return {
                "incident_id": str(outcome.incident_id),
                "unlocated": outcome.assignment.is_unlocated,
                "boundary_version": outcome.boundary_version,
            }

        @app.task(name=ASSIGN_PENDING_TASK, **_RETRY)
        def assign_pending_incidents() -> dict[str, int]:
            return asdict(service.assign_pending())

        @app.task(name=REASSIGN_OPEN_TASK, **_RETRY)
        def reassign_open_incidents() -> dict[str, int]:
            result = service.reassign_open_incidents()
            logger.info("re-assigned open Incidents: %s", result)
            return asdict(result)

        self.assign_incident: Task = assign_incident_geography
        self.assign_pending: Task = assign_pending_incidents
        self.reassign_open: Task = reassign_open_incidents

        schedule = dict(app.conf.beat_schedule or {})
        schedule[ASSIGN_PENDING_TASK] = {
            "task": ASSIGN_PENDING_TASK,
            "schedule": pending_sweep_interval.total_seconds(),
            # A sweep older than its interval is superseded by the next one.
            "options": {"expires": pending_sweep_interval.total_seconds()},
        }
        schedule[REASSIGN_OPEN_TASK] = {"task": REASSIGN_OPEN_TASK, "schedule": reassign_sweep_interval.total_seconds()}
        app.conf.beat_schedule = schedule

    def enqueue_assignment(self, incident_id: UUID) -> bool:
        """Queue the first assignment of an Incident; call after its creation commits.

        Returns ``False`` if the message could not be sent. Incident creation must not fail for
        that: the pending sweep assigns the Incident within the 60 s target.
        """
        try:
            self.assign_incident.apply_async(args=[str(incident_id)])
        except Exception:
            logger.warning("could not enqueue geographic assignment of Incident %s; the pending sweep will", incident_id, exc_info=True)
            return False
        return True

    def on_boundaries_loaded(self, event: BoundariesLoaded) -> None:
        """``GeoExchangeService`` hook: re-assign open Incidents now that the load has committed."""
        logger.info(
            "boundary load %s by %s changed %d Geographic_Units; re-assigning open Incidents",
            event.import_id,
            event.applied_by,
            len(event.added_unit_ids) + len(event.changed_unit_ids) + len(event.removed_unit_ids),
        )
        self.reassign_open.apply_async()


def create_worker_app(env: Mapping[str, str] | None = None) -> tuple[Celery, AssignmentTasks]:
    """Celery app for a worker or Beat process, configured from ``ROADFIX_DATABASE_URL`` and
    ``ROADFIX_CELERY_BROKER_URL`` (the Redis broker)."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    service = GeographicAssignmentService(factory, AccessControl(factory, AuditLog()))
    app = Celery("roadfix-geo-assignment", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    return app, AssignmentTasks(app, service)
