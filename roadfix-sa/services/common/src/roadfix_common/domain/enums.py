"""Shared domain enumerations for RoadFix SA.

Every value matches the glossary of the national-pothole-management requirements, so the
strings stored in the database, sent over the API and shown in error messages are the
spec's own terms. Members are ``StrEnum`` so they compare equal to, and serialise as,
their string value.
"""

from __future__ import annotations

from enum import StrEnum


class Severity(StrEnum):
    """Standard Incident grade (BR-2.4; Requirements 5.6, 8.1)."""

    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"
    CRITICAL = "Critical"


class IncidentStatus(StrEnum):
    """Lifecycle status of an Incident (glossary: Incident status)."""

    RECEIVED = "received"
    VERIFIED = "verified"
    ASSIGNED = "assigned"
    SCHEDULED = "scheduled"
    REPAIRED = "repaired"
    CLOSED = "closed"
    REJECTED = "rejected"

    @property
    def is_open(self) -> bool:
        """True for an Open Incident: received, verified, assigned or scheduled (Requirement 5.1)."""
        return self in OPEN_INCIDENT_STATUSES


OPEN_INCIDENT_STATUSES: frozenset[IncidentStatus] = frozenset(
    {
        IncidentStatus.RECEIVED,
        IncidentStatus.VERIFIED,
        IncidentStatus.ASSIGNED,
        IncidentStatus.SCHEDULED,
    }
)


class CandidateIncidentState(StrEnum):
    """State of a Candidate_Incident (glossary: Candidate_Incident state).

    Only ``OPEN`` Candidate_Incidents receive new Signals.
    """

    OPEN = "open"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CONVERTED = "converted"


class GeographicLevel(StrEnum):
    """Level of a Geographic_Unit node in the Geographic_Hierarchy (Requirement 1.1)."""

    NATIONAL = "National"
    PROVINCE = "Province"
    MUNICIPALITY = "Municipality"
    SETTLEMENT_AREA = "Settlement_Area"


class AuthorityType(StrEnum):
    """Kind of road-owning body (glossary: Authority)."""

    SANRAL = "SANRAL"
    PROVINCIAL_ROADS_DEPARTMENT = "provincial roads department"
    METRO_ROAD_AGENCY = "metro road agency"
    DISTRICT_MUNICIPALITY = "district municipality"
    LOCAL_MUNICIPALITY = "local municipality"


class ReportChannel(StrEnum):
    """Submission channel recorded on each Report (Requirement 4.11)."""

    MOBILE_APP = "mobile app"
    LITE_WEB_APP = "lite web app"
    WHATSAPP = "WhatsApp"
    USSD = "USSD"
    CALL_CENTRE = "call centre"


APP_REPORT_CHANNELS: frozenset[ReportChannel] = frozenset({ReportChannel.MOBILE_APP, ReportChannel.LITE_WEB_APP})
"""Channels whose Reports carry device GPS and in-app photos (Requirements 4.1, 4.3, 4.10)."""


class ReportLocationSource(StrEnum):
    """How a Report's location was obtained (Requirements 4.1, 4.5).

    Mobile app and lite web app Reports use the device GPS; USSD and WhatsApp Reports use a
    location shared through the channel; call-centre Reports use a location captured by the
    operator.
    """

    DEVICE_GPS = "device GPS"
    SHARED_THROUGH_CHANNEL = "shared through channel"
    CAPTURED_BY_OPERATOR = "captured by operator"


class MunicipalityType(StrEnum):
    """Classification of a Municipality (Requirement 1.2)."""

    METRO = "Metro"
    DISTRICT = "District"
    LOCAL = "Local"


class SettlementArea(StrEnum):
    """Urban (city or town) or Rural classification of a location within a Municipality."""

    URBAN = "Urban"
    RURAL = "Rural"


class Role(StrEnum):
    """The 11 Platform roles (Requirements 17.1 and 28.1)."""

    PUBLIC_REPORTER = "public_reporter"
    TRIAGE_OFFICER = "triage_officer"
    ROADS_MANAGER = "roads_manager"
    INSPECTOR = "inspector"
    CONTRACTOR = "contractor"
    WAR_ROOM_OPERATOR = "war_room_operator"
    AUDITOR = "auditor"
    PLATFORM_ADMINISTRATOR = "platform_administrator"
    DRONE_OPERATOR = "drone_operator"
    INFORMATION_OFFICER = "information_officer"
    MODEL_REVIEWER = "model_reviewer"

    @property
    def requires_mfa(self) -> bool:
        """Every role other than public reporter must pass MFA at sign-in (Requirement 17.4)."""
        return self is not Role.PUBLIC_REPORTER


class SignalSourceType(StrEnum):
    """Type of a registered Signal_Source (glossary: Signal_Source)."""

    WAZE_ALERT = "waze_alert"
    FLEET_TELEMATICS = "fleet_telematics"
    PHONE_VIBRATION = "phone_vibration"
    EDGE_KIT = "edge_kit"
    DRONE = "drone"


class SignalSourceStatus(StrEnum):
    """Status of a Signal_Source (glossary: Signal_Source status)."""

    INACTIVE = "inactive"
    ACTIVE = "active"
    DEGRADED = "degraded"
    SUSPENDED = "suspended"


class FlightRequestStatus(StrEnum):
    """State of a Flight_Request (glossary: Flight_Request status)."""

    CREATED = "created"
    APPROVED = "approved"
    OFFERED = "offered"
    ASSIGNED = "assigned"
    COMPLETED = "completed"
    OVERDUE = "overdue"
    NO_OPERATOR_AVAILABLE = "no operator available"


class AuditActionType(StrEnum):
    """Action type recorded on each Audit_Log entry (Requirement 16.1).

    The first five are the actions the Audit_Log must record. ``REJECTED_ATTEMPT`` records an
    attempt the Platform refused (for example a change to an existing Audit_Log entry,
    Requirement 16.7); the attempted action is held in the entry's new value.
    """

    CREATE = "create"
    CHANGE = "change"
    DELETE = "delete"
    APPROVE = "approve"
    PAY = "pay"
    REJECTED_ATTEMPT = "rejected attempt"


class TriageReason(StrEnum):
    """Why an item is in the War_Room triage queue (glossary: War_Room triage queue).

    ``UNLOCATED`` comes from geographic assignment (Requirement 1.5); the others are the
    Routing_Engine markers (Requirements 6.3, 6.4, 18.7).
    """

    UNLOCATED = "unlocated"
    AMBIGUOUS_OWNERSHIP = "ambiguous ownership"
    NO_ROAD_MATCH = "no road match"
    ROUTING_BLOCKED = "routing blocked"


ROUTING_TRIAGE_REASONS: frozenset[TriageReason] = frozenset(
    {TriageReason.AMBIGUOUS_OWNERSHIP, TriageReason.NO_ROAD_MATCH, TriageReason.ROUTING_BLOCKED}
)
"""Triage queue reasons that leave a verified Incident without an Authority (6.3, 6.4, 18.7)."""


class AssignmentMethod(StrEnum):
    """How an Incident came to be assigned to an Authority (``incident_assignment.method``).

    Only ``ROUTING_ENGINE`` assignments count towards the auto-assignment rate (Requirement 6.11),
    and only while no later assignment of another method follows them.
    """

    ROUTING_ENGINE = "routing engine"
    WAR_ROOM = "war room"
    OWNERSHIP_DISPUTE = "ownership dispute"
    COLD_MIX_FOLLOW_UP = "cold-mix follow-up"
    """The Work_Order_Service created a follow-up Incident for permanent repair, assigned to the
    original Incident's Authority (Requirement 10.6)."""


class OwnershipDisputeStatus(StrEnum):
    """State of an ownership dispute (Requirements 6.6-6.10).

    A dispute is ``OPEN`` from creation until a War_Room_Operator resolves it; only open
    disputes count towards the 5-working-day escalation (6.10).
    """

    OPEN = "open"
    RESOLVED = "resolved"


class OwnershipDisputeResolution(StrEnum):
    """How a War_Room_Operator resolved an ownership dispute."""

    REASSIGNED = "reassigned"
    """In favour of a different Authority: Incident reassigned, Road_Ownership_Map updated (6.8)."""
    CONFIRMED = "confirmed"
    """The current Authority was confirmed; nothing else changes (6.9)."""


class DisputeNotificationRecipient(StrEnum):
    """Who an ownership dispute notification is for (Requirements 6.6, 6.8, 6.9)."""

    WAR_ROOM = "war room"
    """A new dispute; due within 15 minutes of its creation (6.6)."""
    PREVIOUS_AUTHORITY = "previous authority"
    NEW_AUTHORITY = "new authority"
    DISPUTING_AUTHORITY = "disputing authority"


class EscalationTier(StrEnum):
    """Acknowledgement escalation tier of an unacknowledged assigned Incident (Requirements 8.2-8.4).

    Tier ``n`` falls due ``n`` acknowledgement SLA periods after the current assignment.
    """

    ROADS_MANAGER = "roads manager"
    """First tier: the Authority Roads_Manager is notified (8.2)."""
    HEAD_OF_DEPARTMENT = "head of department"
    """Second tier: the Authority head of department is notified (8.3)."""
    WAR_ROOM = "war room"
    """Third tier: the Incident joins the War_Room escalation queue and the War_Room is notified (8.4)."""

    @property
    def level(self) -> int:
        """1, 2 or 3: the number of acknowledgement SLA periods after which the tier is due."""
        return _ESCALATION_LEVELS[self]

    @classmethod
    def of_level(cls, level: int) -> EscalationTier:
        for tier, tier_level in _ESCALATION_LEVELS.items():
            if tier_level == level:
                return tier
        raise ValueError(f"no escalation tier of level {level}")


_ESCALATION_LEVELS: dict[EscalationTier, int] = {
    EscalationTier.ROADS_MANAGER: 1,
    EscalationTier.HEAD_OF_DEPARTMENT: 2,
    EscalationTier.WAR_ROOM: 3,
}


class EscalationRecipient(StrEnum):
    """Who an Escalation_Service notification is for (Requirements 6.10, 8.2-8.4)."""

    ROADS_MANAGER = "roads manager"
    HEAD_OF_DEPARTMENT = "head of department"
    WAR_ROOM = "war room"
    WAR_ROOM_HEAD = "war room head"
    """An ownership dispute unresolved for 5 working days (6.10)."""


class RejectionReason(StrEnum):
    """Reason a Triage_Officer gives when rejecting an Incident or a Candidate_Incident.

    ``OTHER_ROAD_DEFECT`` is valid only for Candidate_Incidents (Requirement 24.9); an
    Incident may only be rejected with the first three reasons (Requirements 5.5, 5.8).
    """

    NOT_A_POTHOLE = "not a pothole"
    DUPLICATE = "duplicate"
    PRIVATE_PROPERTY = "private property"
    OTHER_ROAD_DEFECT = "other road defect"


INCIDENT_REJECTION_REASONS: frozenset[RejectionReason] = frozenset(
    {
        RejectionReason.NOT_A_POTHOLE,
        RejectionReason.DUPLICATE,
        RejectionReason.PRIVATE_PROPERTY,
    }
)

CANDIDATE_INCIDENT_REJECTION_REASONS: frozenset[RejectionReason] = frozenset(RejectionReason)

RISK_SCORED_STATUSES: frozenset[IncidentStatus] = frozenset(
    {IncidentStatus.VERIFIED, IncidentStatus.ASSIGNED, IncidentStatus.SCHEDULED}
)
"""Incidents the Risk_Engine scores and keeps current (Requirements 9.1, 9.4, 9.5). The score
of an Incident that moves on (repaired, closed, rejected) is kept as it last was."""


class WorkPackageStatus(StrEnum):
    """State of a work package (Requirements 9.6, 9.8).

    A work package is ``OPEN`` from creation until it is closed; an Incident may be in at most
    one open work package (9.8).
    """

    OPEN = "open"
    CLOSED = "closed"


class WorkOrderStatus(StrEnum):
    """State of a Work_Order (Requirements 10.1, 10.7).

    A Work_Order is ``OPEN`` from creation until it is closed with its repair records; an
    Incident may be on at most one open Work_Order (10.8).
    """

    OPEN = "open"
    CLOSED = "closed"


WORK_ORDER_ELIGIBLE_STATUSES: frozenset[IncidentStatus] = frozenset({IncidentStatus.VERIFIED, IncidentStatus.ASSIGNED})
"""Incident statuses that may be put on a new Work_Order (Requirement 10.8)."""


class RepairMethod(StrEnum):
    """The approved pothole repair methods (Requirement 10.5), after the Sabita and SANRAL
    pothole repair guidelines. A repair record naming any other method is rejected.

    ``TEMPORARY_COLD_MIX`` is the only temporary method: closing a Work_Order with it creates a
    follow-up Incident for permanent repair (10.6). The list is a database CHECK on
    ``repair_record.repair_method``; changing it needs a migration.
    """

    TEMPORARY_COLD_MIX = "temporary cold-mix patch"
    """Throw-and-roll emergency repair with cold premix asphalt."""
    HOT_MIX_PATCH = "hot-mix asphalt patch"
    """Cut square, clean, tack coat, fill with hot-mix asphalt and compact."""
    SPRAY_INJECTION = "spray injection patch"
    INFRARED = "infrared asphalt repair"
    FULL_DEPTH = "full-depth base repair"
    """Excavate and reinstate the base and surfacing layers."""

    @property
    def is_temporary(self) -> bool:
        return self in TEMPORARY_REPAIR_METHODS


TEMPORARY_REPAIR_METHODS: frozenset[RepairMethod] = frozenset({RepairMethod.TEMPORARY_COLD_MIX})
"""Repair methods that need a follow-up Incident for permanent repair (Requirement 10.6)."""


class RepairEvidenceKind(StrEnum):
    """The two Repair_Evidence photos of an Incident on a Work_Order (Requirement 10.4)."""

    BEFORE = "before"
    AFTER = "after"


class InspectionStatus(StrEnum):
    """State of an independent inspection of one repair (Requirements 11.1, 11.3, 11.4)."""

    PENDING = "pending"
    PASSED = "passed"
    FAILED = "failed"


class InspectionSelection(StrEnum):
    """Why the QA_Service selected a repaired Incident for inspection (Requirement 11.1)."""

    HIGH_OR_CRITICAL = "High or Critical"
    """Every repaired High and Critical Incident is inspected."""
    SAMPLED = "sampled"
    """A Low or Medium repair drawn at the Authority's inspection sample rate."""
    SEVERITY_UNKNOWN = "severity unknown"
    """A repaired Incident without a Severity; inspected, as the safe choice."""


class InspectionResult(StrEnum):
    """An Inspector's decision on an inspection (Requirements 11.3, 11.4)."""

    PASS = "pass"
    FAIL = "fail"


class WarrantyStartCause(StrEnum):
    """What started a repair's Warranty_Period (Requirements 11.2, 11.3)."""

    CLOSED_WITHOUT_INSPECTION = "closed without inspection"
    """Not selected for inspection: started on the Work_Order closure date (11.2)."""
    INSPECTION_PASSED = "inspection passed"
    """Started on the date of the pass decision (11.3)."""


class ReworkCause(StrEnum):
    """Why an Incident must be repaired by the original Contractor at R0 (Requirements 11.4, 11.7)."""

    FAILED_INSPECTION = "failed inspection"
    WARRANTY_CLAIM = "warranty claim"
    """A new Incident within merge distance of a repair still under warranty (11.7)."""


class ProximityFeatureKind(StrEnum):
    """Kind of facility counted by a proximity factor of the Risk_Score (Requirement 9.1)."""

    SCHOOL = "school"
    CLINIC = "clinic"
    FREIGHT_ROUTE = "freight route"


class FinanceAlertKind(StrEnum):
    """One-time Finance_Module alert of an Authority and financial year (Requirements 12.7, 12.8)."""

    BUDGET_90_PERCENT_USED = "budget 90% used"
    """Spend first exceeded 90% of the Budget_Allocation (12.7)."""
    NO_BUDGET_RECORDED = "no budget recorded"
    """A Work_Order closed in a financial year without a Budget_Allocation (12.8)."""


class FinanceAlertRecipient(StrEnum):
    """Who a Finance_Module alert notification is for (Requirements 12.7, 12.8)."""

    ROADS_MANAGER = "roads manager"
    """The Authority's Roads_Manager."""
    WAR_ROOM = "war room"


class CampaignStatus(StrEnum):
    """Lifecycle status of a Campaign (Requirements 2.1, 2.8, 2.9)."""

    SCHEDULED = "scheduled"
    """Created with a start date after the current SAST date."""
    ACTIVE = "active"
    """From 00:00:00 SAST on the start date; Incidents are included (2.7)."""
    CLOSED = "closed"
    """After 23:59:59 SAST on the end date; Campaign_Metrics are frozen (2.8)."""


class CampaignTargetMeasure(StrEnum):
    """Measure of a Campaign target for one Geographic_Unit (Requirement 2.3)."""

    INCIDENTS_REPAIRED = "incidents repaired"
    """Number of Incidents repaired: a whole number from 1 to 1,000,000."""
    MEDIAN_REPAIR_TIME = "median repair time"
    """Median repair time of one Severity: 1 to 8,760 hours."""
    SLA_COMPLIANCE_RATE = "SLA compliance rate"
    """0% to 100%, to one decimal place."""


class CampaignInclusion(StrEnum):
    """Why an Incident is a Campaign Incident (Requirement 2.7)."""

    OPEN_AT_START = "open at start"
    """Located in scope with a status other than closed or rejected on the start date."""
    REPORTED_DURING_CAMPAIGN = "reported during campaign"
    """Located in scope and reported from the start date to the end date."""


class FirstDetectionSource(StrEnum):
    """How an Incident was first detected (Requirement 27.3): the Signal_Source type of its
    earliest linked Signal, or ``report`` when its first linked item was a Report."""

    REPORT = "report"
    WAZE_ALERT = SignalSourceType.WAZE_ALERT.value
    FLEET_TELEMATICS = SignalSourceType.FLEET_TELEMATICS.value
    PHONE_VIBRATION = SignalSourceType.PHONE_VIBRATION.value
    EDGE_KIT = SignalSourceType.EDGE_KIT.value
    DRONE = SignalSourceType.DRONE.value

    @property
    def is_remote(self) -> bool:
        """True when the Incident was first detected by a Signal rather than a Report (27.1)."""
        return self is not FirstDetectionSource.REPORT


class DashboardMetric(StrEnum):
    """Additive Campaign_Metric held per Campaign and Settlement_Area by the dashboard
    aggregation worker (design: Roll-up aggregation model; Requirements 3.5-3.9, 8.6, 27.1).

    Every value is a count or a Rand amount, so a parent Geographic_Unit's value is the sum of
    its Settlement_Areas' values. Shares, rates, medians and per-repair costs are not stored:
    they are recomputed at each node from these sums (for example SLA compliance is
    ``REPAIRED_WITHIN_SLA / SLA_DIVISOR``) or from the per-Incident facts.
    """

    INCIDENTS = "incidents"
    """Campaign Incidents identified (every status)."""
    OPEN_BACKLOG = "open backlog"
    """Open Campaign Incidents: received, verified, assigned or scheduled."""
    STATUS_RECEIVED = "status received"
    STATUS_VERIFIED = "status verified"
    STATUS_ASSIGNED = "status assigned"
    STATUS_SCHEDULED = "status scheduled"
    STATUS_REPAIRED = "status repaired"
    STATUS_CLOSED = "status closed"
    STATUS_REJECTED = "status rejected"
    OPEN_LOW = "open Low"
    OPEN_MEDIUM = "open Medium"
    OPEN_HIGH = "open High"
    OPEN_CRITICAL = "open Critical"
    OPEN_UNGRADED = "open ungraded"
    """Open Campaign Incidents not yet graded (3.6)."""
    REPAIRED = "repaired"
    """Campaign Incidents with status repaired or closed (3.8 divisor, 2.3 target)."""
    REPAIRED_WITHIN_SLA = "repaired within SLA"
    """Repaired or closed without an SLA_Breach mark (3.7 numerator)."""
    SLA_DIVISOR = "repaired or SLA breached"
    """Repaired or closed, or marked with an SLA_Breach (3.7 divisor)."""
    SLA_BREACH = "SLA breach"
    """Marked with an SLA_Breach (8.5), kept after repair."""
    SLA_BREACH_OPEN = "SLA breach not repaired"
    """Marked with an SLA_Breach and not yet repaired: the SLA breach list (8.6)."""
    VERIFIED = "verified"
    """Reached status verified at any time (27.1)."""
    REMOTELY_DETECTED = "remotely detected"
    """First detected by a Signal rather than a Report (27.1)."""
    SPEND = "spend"
    """Rand: Spend on the Campaign Incidents from Work_Orders closed in the Campaign period."""
    BUDGET_ALLOCATION = "budget allocation"
    """Rand: Budget_Allocation split amounts recorded against the Settlement_Area for
    financial years overlapping the Campaign period."""

    @property
    def is_rand(self) -> bool:
        return self in (DashboardMetric.SPEND, DashboardMetric.BUDGET_ALLOCATION)
