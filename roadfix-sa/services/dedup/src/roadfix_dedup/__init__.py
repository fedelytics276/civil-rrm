"""RoadFix SA Dedup_Service (Requirements 5.1-5.4).

* :class:`DedupService`: the Reporting_Service hand-off handler. Merges each Report into the
  nearest open Incident within that Incident's merge distance, else creates an Incident with
  status ``received``; links the reporter, audits the merge and triggers the geographic
  assignment of new Incidents.
* :func:`merge_distance_of`, :func:`nearest_merge_target`, :func:`linked_reporters`: the
  queries behind the decision, usable by triage.
* :mod:`~roadfix_dedup.tasks`: the intake worker wiring.
* :class:`TriageService` / :func:`create_triage_router` (:mod:`~roadfix_dedup.triage`):
  Triage_Officer verify, reject and merge (Requirements 5.5-5.9), publishing
  :class:`~roadfix_common.events.IncidentStatusChanged` events after commit.

The linked-Report count is kept by the database (Alembic revision ``0006`` in ``db/migrations``).
"""

from roadfix_dedup.service import (
    DEDUP_ACTOR,
    INCIDENT_RECORD_TYPE,
    LOCK_CELL_DEGREES,
    MAX_MERGE_DISTANCE_M,
    PLATFORM_MERGE_DISTANCE_M,
    DedupAction,
    DedupConflict,
    DedupOutcome,
    DedupService,
    LinkedReporter,
    MergeTarget,
    ReportNotFound,
    linked_reporters,
    merge_distance_of,
    nearest_merge_target,
    neighbourhood_lock_keys,
)
from roadfix_dedup.triage import (
    TRIAGE_REJECTABLE_STATUSES,
    IncidentMergeOutcome,
    IncidentNotFound,
    IncidentTriageOutcome,
    MergeIncidentsRequest,
    RejectIncidentRequest,
    TriageError,
    TriageIncidentQueue,
    TriageInputInvalid,
    TriageQueueItem,
    TriageService,
    TriageStateConflict,
    VerifyIncidentRequest,
    create_triage_router,
    parse_merge,
    parse_rejection_reason,
    parse_severity,
    triage_authority,
)

__all__ = [
    "TRIAGE_REJECTABLE_STATUSES",
    "IncidentMergeOutcome",
    "IncidentNotFound",
    "IncidentTriageOutcome",
    "MergeIncidentsRequest",
    "RejectIncidentRequest",
    "TriageError",
    "TriageIncidentQueue",
    "TriageInputInvalid",
    "TriageQueueItem",
    "TriageService",
    "TriageStateConflict",
    "VerifyIncidentRequest",
    "create_triage_router",
    "parse_merge",
    "parse_rejection_reason",
    "parse_severity",
    "triage_authority",
    "DEDUP_ACTOR",
    "INCIDENT_RECORD_TYPE",
    "LOCK_CELL_DEGREES",
    "MAX_MERGE_DISTANCE_M",
    "PLATFORM_MERGE_DISTANCE_M",
    "DedupAction",
    "DedupConflict",
    "DedupOutcome",
    "DedupService",
    "LinkedReporter",
    "MergeTarget",
    "ReportNotFound",
    "linked_reporters",
    "merge_distance_of",
    "nearest_merge_target",
    "neighbourhood_lock_keys",
]
