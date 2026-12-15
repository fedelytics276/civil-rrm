"""Reporting_Service: create Reports, offline flushes and status look-ups (Requirements 4.1-4.3, 4.5-4.7,
4.10-4.12, 4.14, 19.3-19.5).

Every channel ends in :meth:`ReportingService.create`, which commits in one transaction the
Report (with its channel, location source and any registered reporter), its photo records, its
intake queue row and its Audit_Log entry. Only then is the reference number returned, so a
confirmed Report is never lost (19.3-19.5) and never unaudited (16.1). Photo bytes are written
to the :class:`~roadfix_reporting.photos.PhotoStore` before the transaction and removed again if
it does not commit.

A Report submitted again with the same device or channel id (``idempotency_key``, unique per
channel) returns the Report already created, so a retried upload never creates a second one.

Reporters need no account (4.6). A request with a valid token is a registered reporter's: the
Report is linked to the OIDC subject (and ``app_user`` id when there is one) for status tracking
and notifications (4.7).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import Row, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.clock import Clock, to_sast
from roadfix_common.domain import IncidentStatus, ReportChannel, ReportLocationSource
from roadfix_reporting.intake import IntakeQueue
from roadfix_reporting.photos import CapturedPhoto, PhotoStore, photo_key
from roadfix_reporting.reference import new_reference_number, normalise_reference
from roadfix_reporting.validation import GeoPoint, ReportFieldError, ReportRejected, validate_app_report

logger = logging.getLogger(__name__)

REPORT_RECORD_TYPE = "report"
REPORTING_ACTOR = "reporting_service"
"""Audit_Log actor of Reports from anonymous reporters and channel gateways."""
MAX_BATCH_REPORTS = 20
"""A device stores at most 20 Reports while offline (4.4, 4.13), so a flush holds at most 20."""
_REFERENCE_ATTEMPTS = 5


@dataclass(frozen=True, slots=True)
class NewReport:
    """A validated Report from any channel."""

    channel: ReportChannel
    location: GeoPoint
    location_source: ReportLocationSource
    actor: str
    description: str | None = None
    photos: tuple[CapturedPhoto, ...] = ()
    idempotency_key: str | None = None
    reporter_subject: str | None = None
    reporter_user_id: UUID | None = None
    channel_contact: str | None = None
    captured_by: str | None = None
    submitted_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ReportReceipt:
    """Confirmation of receipt: the reference number to show the reporter."""

    report_id: UUID
    reference_number: str
    channel: ReportChannel
    received_at: datetime
    created: bool = True
    """``False`` when the same Report had already been received (a retried upload)."""


class BatchOutcome(StrEnum):
    CREATED = "created"
    ALREADY_RECEIVED = "already received"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class BatchItemResult:
    index: int
    client_report_id: str | None
    outcome: BatchOutcome
    reference_number: str | None = None
    received_at: datetime | None = None
    errors: tuple[ReportFieldError, ...] = field(default_factory=tuple)


class ReportLocation(BaseModel):
    latitude: float
    longitude: float


class ReportDetails(BaseModel):
    """Shown only to the registered reporter the Report is linked to."""

    channel: ReportChannel
    submitted_at: datetime
    description: str | None
    location: ReportLocation
    photo_count: int


class ReportStatus(BaseModel):
    """``GET /reports/{ref}``. ``status`` is the linked Incident's status, or ``received``
    until the Dedup_Service links the Report to an Incident."""

    reference_number: str
    status: IncidentStatus
    received_at: datetime
    passed_to_dedup: bool
    incident_id: UUID | None = None
    rejection_reason: str | None = None
    details: ReportDetails | None = None


class ReportNotFound(LookupError):
    def __init__(self) -> None:
        super().__init__("No Report has this reference number.")


class _NotInserted(Exception):
    """The INSERT hit a unique key: the reference number or the idempotency key."""


_INSERT_REPORT = text(
    "INSERT INTO report (id, reference_number, channel, location, location_source, description,"
    " reporter_user_id, reporter_subject, idempotency_key, channel_contact, captured_by, submitted_at, received_at)"
    " VALUES (:id, :reference_number, :channel, ST_SetSRID(ST_MakePoint(:longitude, :latitude), 4326),"
    " :location_source, :description, :reporter_user_id, :reporter_subject, :idempotency_key, :channel_contact,"
    " :captured_by, :submitted_at, :received_at)"
    " ON CONFLICT DO NOTHING RETURNING id"
)
_INSERT_PHOTO = text(
    "INSERT INTO report_photo (report_id, position, storage_key, content_type, byte_size, sha256, captured_at, location)"
    " VALUES (:report_id, :position, :storage_key, :content_type, :byte_size, :sha256, :captured_at,"
    " ST_SetSRID(ST_MakePoint(:longitude, :latitude), 4326))"
)


class ReportingService:
    def __init__(
        self,
        factory: sessionmaker[Session],
        audit: AuditLog,
        access: AccessControl,
        photos: PhotoStore,
        *,
        intake: IntakeQueue | None = None,
        on_received: Callable[[UUID], None] | None = None,
        reference_numbers: Callable[[], str] = new_reference_number,
    ) -> None:
        self._factory = factory
        self._audit = audit
        self._access = access
        self._photos = photos
        self._intake = intake or IntakeQueue()
        self._on_received = on_received
        self._reference_numbers = reference_numbers

    @property
    def clock(self) -> Clock:
        return self._audit.clock

    # --- App channels ---------------------------------------------------------------------------

    def _reporter(self, principal: Principal | None) -> tuple[str | None, UUID | None, str]:
        """Registered reporter subject, ``app_user`` id and Audit_Log actor; anonymous if no principal."""
        if principal is None:
            return None, None, REPORTING_ACTOR
        self._access.require(principal, Permission.REPORT_SUBMIT, ResourceRef(REPORT_RECORD_TYPE, "new"))
        return principal.subject, principal.user_id, principal.subject

    def submit_app_report(self, principal: Principal | None, payload: Any) -> ReportReceipt:
        """``POST /reports``. Raises :class:`ReportRejected` with every failing field (4.3)."""
        subject, user_id, actor = self._reporter(principal)
        report = validate_app_report(payload)
        return self.create(
            NewReport(
                channel=report.channel,
                location=report.location,
                location_source=ReportLocationSource.DEVICE_GPS,
                actor=actor,
                description=report.description,
                photos=report.photos,
                idempotency_key=str(report.client_report_id) if report.client_report_id else None,
                reporter_subject=subject,
                reporter_user_id=user_id,
                submitted_at=report.submitted_at,
            )
        )

    def submit_batch(self, principal: Principal | None, payload: Any) -> list[BatchItemResult]:
        """``POST /reports/batch``: the device's stored Reports, uploaded in submission order (4.12).

        Each Report is validated and committed on its own, in list order, so every Report before
        a failure keeps its reference number. A Report already received returns its reference.
        """
        subject, user_id, actor = self._reporter(principal)
        items = payload.get("reports") if isinstance(payload, Mapping) else None
        if not isinstance(items, list) or not items:
            raise ReportRejected([ReportFieldError("reports", "Send a list of 1 to 20 stored Reports.")])
        if len(items) > MAX_BATCH_REPORTS:
            raise ReportRejected(
                [ReportFieldError("reports", f"At most {MAX_BATCH_REPORTS} stored Reports can be sent; {len(items)} were sent.")]
            )
        extra = sorted(set(payload) - {"reports"})
        if extra:
            raise ReportRejected([ReportFieldError(name, "Extra inputs are not permitted") for name in extra])

        results: list[BatchItemResult] = []
        for index, item in enumerate(items):
            client_id = item.get("client_report_id") if isinstance(item, Mapping) else None
            client_id = client_id if isinstance(client_id, str) else None
            try:
                report = validate_app_report(item, batch_item=True)
            except ReportRejected as exc:
                results.append(BatchItemResult(index, client_id, BatchOutcome.REJECTED, errors=exc.errors))
                continue
            receipt = self.create(
                NewReport(
                    channel=report.channel,
                    location=report.location,
                    location_source=ReportLocationSource.DEVICE_GPS,
                    actor=actor,
                    description=report.description,
                    photos=report.photos,
                    idempotency_key=str(report.client_report_id),
                    reporter_subject=subject,
                    reporter_user_id=user_id,
                    submitted_at=report.submitted_at,
                )
            )
            results.append(
                BatchItemResult(
                    index,
                    str(report.client_report_id),
                    BatchOutcome.CREATED if receipt.created else BatchOutcome.ALREADY_RECEIVED,
                    reference_number=receipt.reference_number,
                    received_at=receipt.received_at,
                )
            )
        return results

    # --- Creation (every channel) --------------------------------------------------------------

    def create(self, new: NewReport) -> ReportReceipt:
        """Create the Report and confirm receipt, or return the Report already received."""
        if new.idempotency_key is not None:
            existing = self._find_by_key(new.channel, new.idempotency_key)
            if existing is not None:
                return existing
        report_id = uuid4()
        keys = [photo_key(report_id, position) for position in range(1, len(new.photos) + 1)]
        stored: list[str] = []
        receipt: ReportReceipt | None = None
        try:
            for key, photo in zip(keys, new.photos, strict=True):
                self._photos.put(key, photo.content, photo.content_type)
                stored.append(key)
            receipt = self._insert(report_id, new, keys)
        finally:
            if receipt is None or receipt.report_id != report_id:
                self._discard(stored)
        if receipt.created and self._on_received is not None:
            try:
                self._on_received(receipt.report_id)
            except Exception:  # the intake sweep hands the Report off anyway
                logger.warning("on_received hook failed for Report %s", receipt.report_id, exc_info=True)
        return receipt

    def _discard(self, keys: list[str]) -> None:
        for key in keys:
            try:
                self._photos.delete(key)
            except Exception:
                logger.warning("could not remove unreferenced photo %s", key, exc_info=True)

    def _insert(self, report_id: UUID, new: NewReport, keys: list[str]) -> ReportReceipt:
        for _ in range(_REFERENCE_ATTEMPTS):
            reference = self._reference_numbers()
            received_at = self.clock.now()
            submitted_at = to_sast(new.submitted_at) if new.submitted_at is not None else received_at
            try:
                with audited_transaction(self._factory, self._audit) as tx:
                    inserted = tx.session.execute(
                        _INSERT_REPORT,
                        {
                            "id": report_id,
                            "reference_number": reference,
                            "channel": new.channel.value,
                            "longitude": new.location.longitude,
                            "latitude": new.location.latitude,
                            "location_source": new.location_source.value,
                            "description": new.description,
                            "reporter_user_id": new.reporter_user_id,
                            "reporter_subject": new.reporter_subject,
                            "idempotency_key": new.idempotency_key,
                            "channel_contact": new.channel_contact,
                            "captured_by": new.captured_by,
                            "submitted_at": submitted_at,
                            "received_at": received_at,
                        },
                    ).scalar_one_or_none()
                    if inserted is None:
                        raise _NotInserted()
                    for position, (key, photo) in enumerate(zip(keys, new.photos, strict=True), start=1):
                        tx.session.execute(
                            _INSERT_PHOTO,
                            {
                                "report_id": report_id,
                                "position": position,
                                "storage_key": key,
                                "content_type": photo.content_type,
                                "byte_size": len(photo.content),
                                "sha256": photo.sha256,
                                "captured_at": photo.metadata.captured_at,
                                "longitude": photo.metadata.longitude,
                                "latitude": photo.metadata.latitude,
                            },
                        )
                    entry = self._intake.enqueue(tx.session, report_id, received_at)
                    tx.record(
                        AuditRecord(
                            actor=new.actor,
                            action_type=AuditActionType.CREATE,
                            record_type=REPORT_RECORD_TYPE,
                            record_id=str(report_id),
                            new_value={
                                "reference_number": reference,
                                "channel": new.channel,
                                "location": {"longitude": new.location.longitude, "latitude": new.location.latitude},
                                "location_source": new.location_source,
                                "description": new.description,
                                "photo_count": len(new.photos),
                                "registered_reporter": new.reporter_subject is not None,
                                "captured_by": new.captured_by,
                                "submitted_at": submitted_at,
                                "received_at": received_at,
                                "handoff_tier": entry.tier,
                                "handoff_deadline": entry.handoff_deadline,
                            },
                        )
                    )
            except _NotInserted:
                if new.idempotency_key is not None:
                    existing = self._find_by_key(new.channel, new.idempotency_key)
                    if existing is not None:  # the same Report committed concurrently
                        return existing
                continue  # reference number collision: try another
            return ReportReceipt(report_id, reference, new.channel, received_at)
        raise RuntimeError("could not allocate a unique Report reference number")

    def _find_by_key(self, channel: ReportChannel, key: str) -> ReportReceipt | None:
        with self._factory() as session:
            row = session.execute(
                text(
                    "SELECT id, reference_number, received_at FROM report"
                    " WHERE channel = :channel AND idempotency_key = :key"
                ),
                {"channel": channel.value, "key": key},
            ).one_or_none()
        if row is None:
            return None
        return ReportReceipt(row.id, row.reference_number, channel, to_sast(row.received_at), created=False)

    # --- Status ---------------------------------------------------------------------------------

    def report_status(self, principal: Principal | None, reference: str) -> ReportStatus:
        """``GET /reports/{ref}``: the status for anyone holding the reference number, and the
        Report's own details only for the registered reporter it is linked to."""
        normalised = normalise_reference(reference)
        if normalised is None:
            raise ReportNotFound()
        with self._factory() as session:
            row = session.execute(
                text(
                    "SELECT r.id, r.reference_number, r.channel, r.received_at, r.submitted_at, r.description,"
                    " ST_X(r.location) AS longitude, ST_Y(r.location) AS latitude, r.reporter_subject,"
                    " r.incident_id, i.status AS incident_status, i.rejection_reason, ri.handed_off_at,"
                    " (SELECT count(*) FROM report_photo p WHERE p.report_id = r.id) AS photo_count"
                    " FROM report r LEFT JOIN incident i ON i.id = r.incident_id"
                    " LEFT JOIN report_intake ri ON ri.report_id = r.id"
                    " WHERE r.reference_number = :reference"
                ),
                {"reference": normalised},
            ).one_or_none()
        if row is None:
            raise ReportNotFound()
        return ReportStatus(
            reference_number=row.reference_number,
            status=IncidentStatus(row.incident_status) if row.incident_status else IncidentStatus.RECEIVED,
            received_at=to_sast(row.received_at),
            passed_to_dedup=row.handed_off_at is not None or row.incident_id is not None,
            incident_id=row.incident_id,
            rejection_reason=row.rejection_reason,
            details=self._details(principal, row),
        )

    @staticmethod
    def _details(principal: Principal | None, row: Row[Any]) -> ReportDetails | None:
        if principal is None or row.reporter_subject is None:
            return None
        scope = ResourceScope(owners=frozenset({row.reporter_subject}))
        if not principal.decide(Permission.REPORT_STATUS_READ, scope):
            return None
        return ReportDetails(
            channel=ReportChannel(row.channel),
            submitted_at=to_sast(row.submitted_at),
            description=row.description,
            location=ReportLocation(latitude=row.latitude, longitude=row.longitude),
            photo_count=row.photo_count,
        )
