"""Unit tests for the shared domain enums and decision models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from roadfix_common.domain import (
    AuthorityType,
    CandidateIncidentRejection,
    CandidateIncidentState,
    FlightRequestStatus,
    GeographicLevel,
    IncidentRejection,
    IncidentStatus,
    MunicipalityType,
    RejectionReason,
    ReportChannel,
    Role,
    SettlementArea,
    Severity,
    SeverityGrading,
    SignalSourceStatus,
    SignalSourceType,
)


@pytest.mark.parametrize(
    ("enum", "values"),
    [
        (Severity, ["Low", "Medium", "High", "Critical"]),
        (IncidentStatus, ["received", "verified", "assigned", "scheduled", "repaired", "closed", "rejected"]),
        (CandidateIncidentState, ["open", "confirmed", "rejected", "expired", "converted"]),
        (GeographicLevel, ["National", "Province", "Municipality", "Settlement_Area"]),
        (
            AuthorityType,
            [
                "SANRAL",
                "provincial roads department",
                "metro road agency",
                "district municipality",
                "local municipality",
            ],
        ),
        (ReportChannel, ["mobile app", "lite web app", "WhatsApp", "USSD", "call centre"]),
        (MunicipalityType, ["Metro", "District", "Local"]),
        (SettlementArea, ["Urban", "Rural"]),
        (SignalSourceStatus, ["inactive", "active", "degraded", "suspended"]),
        (
            FlightRequestStatus,
            ["created", "approved", "offered", "assigned", "completed", "overdue", "no operator available"],
        ),
        (RejectionReason, ["not a pothole", "duplicate", "private property", "other road defect"]),
    ],
)
def test_enum_values_match_glossary(enum: type, values: list[str]) -> None:
    assert [member.value for member in enum] == values


def test_eleven_roles_and_only_public_reporter_skips_mfa() -> None:
    assert len(Role) == 11
    assert [role for role in Role if not role.requires_mfa] == [Role.PUBLIC_REPORTER]


def test_five_signal_source_types() -> None:
    assert len(SignalSourceType) == 5


def test_open_incident_statuses() -> None:
    open_statuses = {status for status in IncidentStatus if status.is_open}
    assert open_statuses == {
        IncidentStatus.RECEIVED,
        IncidentStatus.VERIFIED,
        IncidentStatus.ASSIGNED,
        IncidentStatus.SCHEDULED,
    }


def test_severity_grading_accepts_glossary_value_and_refuses_others() -> None:
    assert SeverityGrading.model_validate({"severity": "High"}).severity is Severity.HIGH
    with pytest.raises(ValidationError):
        SeverityGrading.model_validate({"severity": "Severe"})
    with pytest.raises(ValidationError):
        SeverityGrading.model_validate({})


@pytest.mark.parametrize("reason", ["not a pothole", "duplicate", "private property"])
def test_incident_rejection_accepts_incident_reasons(reason: str) -> None:
    assert IncidentRejection.model_validate({"reason": reason}).reason == reason


@pytest.mark.parametrize("payload", [{"reason": "other road defect"}, {"reason": "pothole"}, {}])
def test_incident_rejection_refuses_missing_or_invalid_reason(payload: dict[str, str]) -> None:
    with pytest.raises(ValidationError) as excinfo:
        IncidentRejection.model_validate(payload)
    assert excinfo.value.errors()[0]["loc"] == ("reason",)


def test_candidate_incident_rejection_allows_other_road_defect() -> None:
    for reason in RejectionReason:
        assert CandidateIncidentRejection.model_validate({"reason": reason.value}).reason is reason
    with pytest.raises(ValidationError):
        CandidateIncidentRejection.model_validate({"reason": "pothole"})


def test_models_are_frozen_and_refuse_unknown_fields() -> None:
    grading = SeverityGrading(severity=Severity.LOW)
    with pytest.raises(ValidationError):
        grading.severity = Severity.HIGH  # type: ignore[misc]
    with pytest.raises(ValidationError):
        SeverityGrading.model_validate({"severity": "Low", "extra": 1})
