"""The intake worker: Report hand-off, de-duplication and geographic assignment in one Celery app.

:func:`create_worker_app` registers on one app, sharing one database engine:

* the Reporting_Service intake tasks (:class:`~roadfix_reporting.tasks.IntakeTasks`) with
  :meth:`DedupService.handle` as the hand-off handler, and
* the geographic assignment tasks (:class:`~roadfix_geo_io.assignment.tasks.AssignmentTasks`),
  whose :meth:`~roadfix_geo_io.assignment.tasks.AssignmentTasks.enqueue_assignment` the
  Dedup_Service calls after each new Incident commits (Requirement 1.4), and
* the QA_Service warranty rework linkage tasks (:class:`~roadfix_qa.tasks.WarrantyReworkTasks`),
  whose :meth:`~roadfix_qa.tasks.WarrantyReworkTasks.enqueue_check` is called for the same new
  Incident (Requirement 11.7).

Run one Beat process for the app; its schedule holds the intake dispatch, the assignment
sweeps and the warranty linkage sweep. Both are safe to run concurrently with other workers.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from celery import Celery

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl
from roadfix_common.clock import SystemClock
from roadfix_common.db import create_db_engine, create_session_factory, database_url
from roadfix_dedup.service import DedupService
from roadfix_geo_io.assignment import GeographicAssignmentService
from roadfix_geo_io.assignment.tasks import AssignmentTasks
from roadfix_qa.tasks import WarrantyReworkTasks
from roadfix_qa.warranty import WarrantyService
from roadfix_reporting import IntakeDispatcher
from roadfix_reporting.tasks import BROKER_URL_ENV, IntakeTasks


@dataclass(frozen=True)
class DedupWorker:
    app: Celery
    dedup: DedupService
    intake: IntakeTasks
    assignment: AssignmentTasks
    warranty: WarrantyReworkTasks


def create_worker_app(env: Mapping[str, str] | None = None) -> DedupWorker:
    """Celery app configured from ``ROADFIX_DATABASE_URL`` and ``ROADFIX_CELERY_BROKER_URL``."""
    environ = os.environ if env is None else env
    broker = environ.get(BROKER_URL_ENV)
    if not broker:
        raise RuntimeError(f"{BROKER_URL_ENV} is not set")
    factory = create_session_factory(create_db_engine(database_url(env=environ)))
    clock = SystemClock()
    audit = AuditLog(clock)
    app = Celery("roadfix-intake-dedup", broker=broker)
    app.conf.update(timezone="Africa/Johannesburg", task_acks_late=True, worker_prefetch_multiplier=1)
    access = AccessControl(factory, audit)
    assignment = AssignmentTasks(app, GeographicAssignmentService(factory, access))
    warranty = WarrantyReworkTasks(app, WarrantyService(factory, access))

    def on_incident_created(incident_id: UUID) -> None:
        assignment.enqueue_assignment(incident_id)
        warranty.enqueue_check(incident_id)

    dedup = DedupService(audit, clock=clock, on_incident_created=on_incident_created)
    intake = IntakeTasks(app, IntakeDispatcher(factory, dedup.handle, clock=clock))
    return DedupWorker(app=app, dedup=dedup, intake=intake, assignment=assignment, warranty=warranty)
