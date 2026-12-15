"""Escalation_Service (Requirements 6.10, 8.1-8.5, 8.7).

* :mod:`~roadfix_escalation.timeline`: pure acknowledgement, repair SLA and dispute deadlines.
* :mod:`~roadfix_escalation.service`: acknowledgement, three-tier escalation, SLA_Breach marking,
  dispute escalation and the notification outbox.
* :mod:`~roadfix_escalation.tasks`: the Celery Beat timers and the status-change subscriber.
* :mod:`~roadfix_escalation.api`: the acknowledgement, escalation status and War_Room queue endpoints.
"""

from roadfix_escalation.api import create_escalation_router
from roadfix_escalation.service import (
    ESCALATION_ACTOR,
    Acknowledgement,
    AcknowledgementSweepResult,
    BreachSweepResult,
    DisputeEscalationSweepResult,
    EscalationError,
    EscalationNotification,
    EscalationNotifier,
    EscalationRecord,
    EscalationService,
    IncidentEscalationStatus,
    IncidentNotAcknowledgeable,
    IncidentNotFound,
    InMemoryEscalationNotifier,
    NotificationSweepResult,
    WarRoomEscalationItem,
    WarRoomEscalationQueue,
)
from roadfix_escalation.timeline import (
    DISPUTE_ESCALATION_WORKING_DAYS,
    dispute_escalation_due_at,
    due_tiers,
    is_sla_breached,
    repair_sla_due_at,
    repair_sla_hours,
    tier_due_at,
    tier_reached,
)

__all__ = [
    "DISPUTE_ESCALATION_WORKING_DAYS",
    "ESCALATION_ACTOR",
    "Acknowledgement",
    "AcknowledgementSweepResult",
    "BreachSweepResult",
    "DisputeEscalationSweepResult",
    "EscalationError",
    "EscalationNotification",
    "EscalationNotifier",
    "EscalationRecord",
    "EscalationService",
    "InMemoryEscalationNotifier",
    "IncidentEscalationStatus",
    "IncidentNotAcknowledgeable",
    "IncidentNotFound",
    "NotificationSweepResult",
    "WarRoomEscalationItem",
    "WarRoomEscalationQueue",
    "create_escalation_router",
    "dispute_escalation_due_at",
    "due_tiers",
    "is_sla_breached",
    "repair_sla_due_at",
    "repair_sla_hours",
    "tier_due_at",
    "tier_reached",
]
