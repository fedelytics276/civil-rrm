"""RoadFix SA Reporting_Service (Requirements 4, 19.3-19.5).

* :mod:`~roadfix_reporting.validation`: per-field validation of app Reports (GPS, 1 to 5 in-app
  photos with embedded GPS and capture time, description of at most 500 characters).
* :mod:`~roadfix_reporting.photos`: EXIF inspection and the object-storage port.
* :class:`ReportingService`: Report creation for every channel, offline flushes and status.
* :mod:`~roadfix_reporting.channels`: USSD, WhatsApp and call-centre adapters.
* :mod:`~roadfix_reporting.intake`: the durable intake queue and the pluggable hand-off to the
  Dedup_Service (:data:`HandoffHandler`).
* :mod:`~roadfix_reporting.api` and :mod:`~roadfix_reporting.tasks`: FastAPI routers and Celery tasks.

The database side is Alembic revision ``0005`` in ``db/migrations``.
"""

from roadfix_reporting.channels import (
    CallCentreReport,
    ChannelAdapters,
    ChannelReply,
    UssdRequest,
    WhatsAppMessage,
    WhatsAppReply,
)
from roadfix_reporting.intake import (
    DEFAULT_TIERS,
    DispatchResult,
    Handoff,
    HandoffHandler,
    HandoffTier,
    IntakeBacklog,
    IntakeDispatcher,
    IntakeEntry,
    IntakeQueue,
    IntakeReport,
    tier_for,
)
from roadfix_reporting.photos import (
    CapturedPhoto,
    InMemoryPhotoStore,
    LocalPhotoStore,
    PhotoMetadata,
    PhotoMetadataError,
    PhotoStore,
    inspect_photo,
)
from roadfix_reporting.reference import new_reference_number, normalise_reference
from roadfix_reporting.service import (
    MAX_BATCH_REPORTS,
    REPORT_RECORD_TYPE,
    REPORTING_ACTOR,
    BatchItemResult,
    BatchOutcome,
    NewReport,
    ReportDetails,
    ReportingService,
    ReportNotFound,
    ReportReceipt,
    ReportStatus,
)
from roadfix_reporting.validation import (
    MAX_DESCRIPTION_LENGTH,
    MAX_PHOTOS,
    REPORT_REJECTED_MESSAGE,
    GeoPoint,
    ReportFieldError,
    ReportRejected,
    ValidatedAppReport,
    validate_app_report,
)

__all__ = [
    "DEFAULT_TIERS",
    "MAX_BATCH_REPORTS",
    "MAX_DESCRIPTION_LENGTH",
    "MAX_PHOTOS",
    "REPORTING_ACTOR",
    "REPORT_RECORD_TYPE",
    "REPORT_REJECTED_MESSAGE",
    "BatchItemResult",
    "BatchOutcome",
    "CallCentreReport",
    "CapturedPhoto",
    "ChannelAdapters",
    "ChannelReply",
    "DispatchResult",
    "GeoPoint",
    "Handoff",
    "HandoffHandler",
    "HandoffTier",
    "InMemoryPhotoStore",
    "IntakeBacklog",
    "IntakeDispatcher",
    "IntakeEntry",
    "IntakeQueue",
    "IntakeReport",
    "LocalPhotoStore",
    "NewReport",
    "PhotoMetadata",
    "PhotoMetadataError",
    "PhotoStore",
    "ReportDetails",
    "ReportFieldError",
    "ReportNotFound",
    "ReportReceipt",
    "ReportRejected",
    "ReportStatus",
    "ReportingService",
    "UssdRequest",
    "ValidatedAppReport",
    "WhatsAppMessage",
    "WhatsAppReply",
    "inspect_photo",
    "new_reference_number",
    "normalise_reference",
    "tier_for",
    "validate_app_report",
]
