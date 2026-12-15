"""Incident geographic assignment (Requirements 1.4, 1.5, 1.7, 1.8).

* :mod:`~roadfix_geo_io.assignment.containment`: ``ST_Contains`` matching and the pure
  assignment decision.
* :mod:`~roadfix_geo_io.assignment.service`: first assignment, pending and re-assignment
  sweeps, War_Room manual assignment and the unlocated triage queue.
* :mod:`~roadfix_geo_io.assignment.tasks`: the Celery tasks and Beat schedule.
* :mod:`~roadfix_geo_io.assignment.api`: the War_Room endpoints.
"""

from roadfix_geo_io.assignment.containment import (
    GeographicAssignment,
    LocatedIncidents,
    MunicipalityMatch,
    UnlocatedCause,
    current_boundary_version,
    decide_assignment,
    locate_incidents,
)
from roadfix_geo_io.assignment.service import (
    ASSIGNMENT_ACTOR,
    AssignmentOutcome,
    AssignmentTrigger,
    GeographicAssignmentService,
    IncidentGeography,
    IncidentNotFound,
    IncidentNotUnlocated,
    ManualAssignmentRejected,
    ManualAssignmentRequest,
    SweepResult,
    UnlocatedQueue,
    UnlocatedQueueItem,
)

__all__ = [
    "ASSIGNMENT_ACTOR",
    "AssignmentOutcome",
    "AssignmentTrigger",
    "GeographicAssignment",
    "GeographicAssignmentService",
    "IncidentGeography",
    "IncidentNotFound",
    "IncidentNotUnlocated",
    "LocatedIncidents",
    "ManualAssignmentRejected",
    "ManualAssignmentRequest",
    "MunicipalityMatch",
    "SweepResult",
    "UnlocatedCause",
    "UnlocatedQueue",
    "UnlocatedQueueItem",
    "current_boundary_version",
    "decide_assignment",
    "locate_incidents",
]
