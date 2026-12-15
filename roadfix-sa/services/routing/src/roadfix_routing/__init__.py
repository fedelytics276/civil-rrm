"""Routing_Engine and ownership disputes (Requirements 6.2-6.9, 6.11, 18.7).

* :mod:`~roadfix_routing.engine`: Road_Segment matching within 30 m and the pure routing decision.
* :mod:`~roadfix_routing.service`: routing of verified Incidents, the routing triage queue,
  War_Room assignment and the auto-assignment rate.
* :mod:`~roadfix_routing.disputes`: ownership disputes, their resolution and notifications
  (Requirements 6.6-6.9).
* :mod:`~roadfix_routing.tasks`: the Celery tasks, Beat sweeps and status-change subscriber.
* :mod:`~roadfix_routing.api`: the War_Room, dispute and report endpoints.
"""

from roadfix_routing.api import create_dispute_router, create_routing_router
from roadfix_routing.disputes import (
    DisputeAlreadyResolved,
    DisputeError,
    DisputeNotification,
    DisputeNotifier,
    DisputeQueue,
    DisputeRejected,
    DisputeResolutionRequest,
    DisputeResolutionResult,
    DisputeService,
    DisputeViolation,
    DisputeViolationCode,
    IncidentNotDisputable,
    InMemoryDisputeNotifier,
    OwnershipDispute,
    OwnershipDisputeNotFound,
    OwnershipDisputeRequest,
    dispute_violations,
)
from roadfix_routing.engine import (
    ROUTING_RADIUS_M,
    TIE_TOLERANCE_M,
    RouteDecision,
    RouteKind,
    SegmentCandidate,
    decide_route,
    find_candidates,
)
from roadfix_routing.service import (
    ROUTING_ACTOR,
    AuthorityAssignment,
    AutoAssignmentRate,
    AutoAssignmentRateReport,
    IncidentNotFound,
    IncidentNotInRoutingQueue,
    RoutingError,
    RoutingInputInvalid,
    RoutingOutcome,
    RoutingService,
    RoutingSweepResult,
    RoutingTriageItem,
    RoutingTriageQueue,
    WarRoomAssignmentRequest,
    rate_pct,
)

__all__ = [
    "ROUTING_ACTOR",
    "ROUTING_RADIUS_M",
    "TIE_TOLERANCE_M",
    "AuthorityAssignment",
    "AutoAssignmentRate",
    "AutoAssignmentRateReport",
    "DisputeAlreadyResolved",
    "DisputeError",
    "DisputeNotification",
    "DisputeNotifier",
    "DisputeQueue",
    "DisputeRejected",
    "DisputeResolutionRequest",
    "DisputeResolutionResult",
    "DisputeService",
    "DisputeViolation",
    "DisputeViolationCode",
    "InMemoryDisputeNotifier",
    "IncidentNotDisputable",
    "IncidentNotFound",
    "IncidentNotInRoutingQueue",
    "OwnershipDispute",
    "OwnershipDisputeNotFound",
    "OwnershipDisputeRequest",
    "RouteDecision",
    "RouteKind",
    "RoutingError",
    "RoutingInputInvalid",
    "RoutingOutcome",
    "RoutingService",
    "RoutingSweepResult",
    "RoutingTriageItem",
    "RoutingTriageQueue",
    "SegmentCandidate",
    "WarRoomAssignmentRequest",
    "create_dispute_router",
    "create_routing_router",
    "decide_route",
    "dispute_violations",
    "find_candidates",
    "rate_pct",
]
