"""Shared fixtures for the Dedup_Service tests.

Reports are created through the real Reporting_Service and handed off through its intake
queue, with :meth:`DedupService.handle` as the handler. Database fixtures run on the shared
PostGIS ``db_connection`` (rolled back after each test).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

import pytest
from sqlalchemy import Connection
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl
from roadfix_common.clock import SAST, ManualClock
from roadfix_common.domain import ReportChannel, ReportLocationSource
from roadfix_dedup import DedupService
from roadfix_reporting import GeoPoint, InMemoryPhotoStore, IntakeDispatcher, NewReport, ReportingService

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def audit(clock: ManualClock) -> AuditLog:
    return AuditLog(clock)


@pytest.fixture
def reporting(factory: sessionmaker[Session], audit: AuditLog) -> ReportingService:
    return ReportingService(factory, audit, AccessControl(factory, audit), InMemoryPhotoStore())


@pytest.fixture
def created() -> list[UUID]:
    """Incident ids passed to ``on_incident_created``, in call order."""
    return []


@pytest.fixture
def dedup(audit: AuditLog, clock: ManualClock, created: list[UUID]) -> DedupService:
    return DedupService(audit, clock=clock, on_incident_created=created.append)


@pytest.fixture
def dispatcher(factory: sessionmaker[Session], dedup: DedupService, clock: ManualClock) -> IntakeDispatcher:
    return IntakeDispatcher(factory, dedup.handle, clock=clock)


@pytest.fixture
def receive(reporting: ReportingService) -> Callable[..., UUID]:
    """Receive a call-centre Report at ``point`` (queued for hand-off, not yet handed off)."""
    counter = iter(range(1, 1_000_000))

    def _receive(point: tuple[float, float], *, reporter_subject: str | None = None) -> UUID:
        return reporting.create(
            NewReport(
                channel=ReportChannel.CALL_CENTRE,
                location=GeoPoint(longitude=point[0], latitude=point[1]),
                location_source=ReportLocationSource.CAPTURED_BY_OPERATOR,
                actor="call_centre:agent-7",
                idempotency_key=f"call-{next(counter)}",
                captured_by="agent-7",
                reporter_subject=reporter_subject,
            )
        ).report_id

    return _receive


@pytest.fixture
def submit(receive: Callable[..., UUID], dispatcher: IntakeDispatcher) -> Callable[..., UUID]:
    """Receive a call-centre Report at ``point`` and hand it off to the Dedup_Service."""

    def _submit(point: tuple[float, float], *, reporter_subject: str | None = None) -> UUID:
        report_id = receive(point, reporter_subject=reporter_subject)
        assert dispatcher.dispatch_one() is True
        return report_id

    return _submit
