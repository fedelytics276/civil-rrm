"""Shared Pydantic v2 models for Triage_Officer decisions.

These models validate the decision payloads that every service accepts in the same way:
a verification or confirmation must carry a valid Severity (Requirements 5.6, 5.9, 24.17),
and a rejection must carry a reason allowed for its target (Requirements 5.5, 5.8, 24.9,
24.17). Invalid input raises ``pydantic.ValidationError`` naming the failing field, which
the API layer turns into the per-field error required by the spec.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator

from roadfix_common.domain.enums import (
    CANDIDATE_INCIDENT_REJECTION_REASONS,
    INCIDENT_REJECTION_REASONS,
    RejectionReason,
    Severity,
)


class DomainModel(BaseModel):
    """Base for shared value objects: immutable, and unknown fields are refused."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


def _allowed(reason: RejectionReason, allowed: frozenset[RejectionReason], target: str) -> RejectionReason:
    if reason not in allowed:
        options = ", ".join(f'"{r.value}"' for r in RejectionReason if r in allowed)
        raise ValueError(f'"{reason.value}" is not a valid rejection reason for {target}; use one of {options}')
    return reason


class SeverityGrading(DomainModel):
    """Severity given when verifying an Incident or confirming a Candidate_Incident."""

    severity: Severity


class IncidentRejection(DomainModel):
    """Rejection of an Incident: "not a pothole", "duplicate" or "private property"."""

    reason: RejectionReason

    @field_validator("reason")
    @classmethod
    def _incident_reason(cls, reason: RejectionReason) -> RejectionReason:
        return _allowed(reason, INCIDENT_REJECTION_REASONS, "an Incident")


class CandidateIncidentRejection(DomainModel):
    """Rejection of a Candidate_Incident; also allows "other road defect" (Requirement 24.9)."""

    reason: RejectionReason

    @field_validator("reason")
    @classmethod
    def _candidate_reason(cls, reason: RejectionReason) -> RejectionReason:
        return _allowed(reason, CANDIDATE_INCIDENT_REJECTION_REASONS, "a Candidate_Incident")
