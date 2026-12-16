"""Permission sets of the 11 Platform roles (Requirements 17.1, 17.2, 17.3, 16.5, 28.1).

Each role maps to the permissions it holds and, per permission, the :class:`Scope` of records
the permission covers:

* ``ANY``: every record, across all Authorities (War_Room_Operator and Auditor reads,
  Platform_Administrator functions, Information_Officer and Model_Reviewer functions).
* ``OWN_AUTHORITY``: only records of the Authority named on the user's role binding
  (Triage_Officer and Roads_Manager, Requirement 17.2).
* ``OWN_CONTRACTOR``: only Work_Orders assigned to the Contractor named on the binding.
* ``OWN_RECORDS``: only records that name the user (a reporter's own linked Reports, the
  Flight_Requests offered or assigned to a Drone_Operator and the imagery the operator uploaded).

Anything not listed is denied. The Auditor holds read permissions only (Requirement 16.5); an
import-time check keeps it that way.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from roadfix_common.domain.enums import Role


class Permission(StrEnum):
    """A Platform function a role may be granted. Values are ``<record type>:<action>``."""

    # Reports (public reporter)
    REPORT_SUBMIT = "report:submit"
    REPORT_STATUS_READ = "report:status:read"

    # Incidents and Candidate_Incidents
    INCIDENT_READ = "incident:read"
    INCIDENT_VERIFY = "incident:verify"
    INCIDENT_MERGE = "incident:merge"
    INCIDENT_REJECT = "incident:reject"
    INCIDENT_GRADE = "incident:grade"
    INCIDENT_OWNERSHIP_DISPUTE = "incident:ownership:dispute"
    INCIDENT_OWNERSHIP_RESOLVE = "incident:ownership:resolve"
    INCIDENT_GEOGRAPHY_ASSIGN = "incident:geography:assign"
    INCIDENT_AUTHORITY_ASSIGN = "incident:authority:assign"
    CANDIDATE_INCIDENT_READ = "candidate_incident:read"
    CANDIDATE_INCIDENT_REVIEW = "candidate_incident:review"
    INCIDENT_ACKNOWLEDGE = "incident:acknowledge"
    """Acknowledge an Incident assigned to the Authority; stops the acknowledgement SLA (8.2)."""
    ESCALATION_READ = "escalation:read"

    # Work_Orders, repair evidence and inspections
    WORK_ORDER_READ = "work_order:read"
    WORK_ORDER_CREATE = "work_order:create"
    WORK_ORDER_ASSIGN = "work_order:assign"
    WORK_ORDER_UPDATE = "work_order:update"
    REPAIR_EVIDENCE_SUBMIT = "repair_evidence:submit"
    INSPECTION_RECORD = "inspection:record"

    # Finance
    BUDGET_ALLOCATION_READ = "budget_allocation:read"
    BUDGET_ALLOCATION_RECORD = "budget_allocation:record"
    SPEND_READ = "spend:read"
    REPAIR_COST_READ = "repair_cost:read"

    # Campaigns and dashboards
    CAMPAIGN_CREATE = "campaign:create"
    CAMPAIGN_PARTICIPATION_CONFIRM = "campaign:participation:confirm"
    AUTHORITY_DASHBOARD_READ = "authority_dashboard:read"
    CAMPAIGN_DASHBOARD_READ = "campaign_dashboard:read"
    """Campaign_Metrics; an own-Authority grant limits units below Province to the jurisdiction (3.15)."""

    # Audit_Log
    AUDIT_LOG_READ = "audit_log:read"

    # Platform administration
    USER_ACCOUNT_READ = "user_account:read"
    USER_ACCOUNT_MANAGE = "user_account:manage"
    ROLE_BINDING_MANAGE = "role_binding:manage"
    CONFIG_READ = "config:read"
    CONFIG_MANAGE = "config:manage"
    SLA_MANAGE = "sla:manage"
    ROAD_OWNERSHIP_MAP_MANAGE = "road_ownership_map:manage"
    SIGNAL_SOURCE_MANAGE = "signal_source:manage"

    # Remote detection (Requirement 28.1)
    FLIGHT_REQUEST_READ = "flight_request:read"
    FLIGHT_PLAN_SUBMIT = "flight_plan:submit"
    DRONE_IMAGERY_UPLOAD = "drone_imagery:upload"
    RAW_IMAGERY_READ = "raw_imagery:read"
    DPIA_APPROVE = "dpia:approve"
    RAW_IMAGERY_ACCESS_GRANT = "raw_imagery_access:grant"
    RAW_IMAGERY_ACCESS_REVOKE = "raw_imagery_access:revoke"
    RAW_IMAGERY_ACCESS_LOG_READ = "raw_imagery_access_log:read"
    DETECTION_MODEL_REVIEW = "detection_model:review"
    MODEL_PERFORMANCE_READ = "model_performance:read"

    @property
    def is_read(self) -> bool:
        """True for permissions that only view records."""
        return self.value.endswith(":read")


class Scope(StrEnum):
    """Which records a granted permission covers."""

    ANY = "any"
    OWN_AUTHORITY = "own_authority"
    OWN_CONTRACTOR = "own_contractor"
    OWN_RECORDS = "own_records"


AUTHORITY_SCOPED_ROLES: frozenset[Role] = frozenset({Role.TRIAGE_OFFICER, Role.ROADS_MANAGER})
"""Authority users: every role binding names one Authority (Requirement 17.2)."""

P = Permission
_ANY = Scope.ANY
_OWN_AUTHORITY = Scope.OWN_AUTHORITY

_ROLE_PERMISSIONS: dict[Role, dict[Permission, Scope]] = {
    Role.PUBLIC_REPORTER: {
        P.REPORT_SUBMIT: _ANY,
        P.REPORT_STATUS_READ: Scope.OWN_RECORDS,
    },
    Role.TRIAGE_OFFICER: {
        P.INCIDENT_READ: _OWN_AUTHORITY,
        P.INCIDENT_VERIFY: _OWN_AUTHORITY,
        P.INCIDENT_MERGE: _OWN_AUTHORITY,
        P.INCIDENT_REJECT: _OWN_AUTHORITY,
        P.INCIDENT_GRADE: _OWN_AUTHORITY,
        P.INCIDENT_OWNERSHIP_DISPUTE: _OWN_AUTHORITY,
        P.INCIDENT_ACKNOWLEDGE: _OWN_AUTHORITY,
        P.CANDIDATE_INCIDENT_READ: _OWN_AUTHORITY,
        P.CANDIDATE_INCIDENT_REVIEW: _OWN_AUTHORITY,
        P.WORK_ORDER_READ: _OWN_AUTHORITY,
        P.BUDGET_ALLOCATION_READ: _OWN_AUTHORITY,
    },
    Role.ROADS_MANAGER: {
        P.INCIDENT_READ: _OWN_AUTHORITY,
        P.INCIDENT_ACKNOWLEDGE: _OWN_AUTHORITY,
        P.WORK_ORDER_READ: _OWN_AUTHORITY,
        P.WORK_ORDER_CREATE: _OWN_AUTHORITY,
        P.WORK_ORDER_ASSIGN: _OWN_AUTHORITY,
        # Close Work_Orders and record planned closures in the portal (10.7, 10.11), and record
        # repair records for the Authority's Work_Orders (10.5).
        P.WORK_ORDER_UPDATE: _OWN_AUTHORITY,
        P.REPAIR_EVIDENCE_SUBMIT: _OWN_AUTHORITY,
        P.BUDGET_ALLOCATION_READ: _OWN_AUTHORITY,
        P.BUDGET_ALLOCATION_RECORD: _OWN_AUTHORITY,
        P.SPEND_READ: _OWN_AUTHORITY,
        P.REPAIR_COST_READ: _OWN_AUTHORITY,
        P.CAMPAIGN_PARTICIPATION_CONFIRM: _OWN_AUTHORITY,
        P.AUTHORITY_DASHBOARD_READ: _OWN_AUTHORITY,
        P.CAMPAIGN_DASHBOARD_READ: _OWN_AUTHORITY,
    },
    Role.INSPECTOR: {
        # Which repairs need inspection is decided by the QA_Service, not by IAM.
        P.INSPECTION_RECORD: _ANY,
    },
    Role.CONTRACTOR: {
        P.WORK_ORDER_READ: Scope.OWN_CONTRACTOR,
        P.WORK_ORDER_UPDATE: Scope.OWN_CONTRACTOR,
        P.REPAIR_EVIDENCE_SUBMIT: Scope.OWN_CONTRACTOR,
    },
    Role.WAR_ROOM_OPERATOR: {
        P.INCIDENT_READ: _ANY,
        P.CANDIDATE_INCIDENT_READ: _ANY,
        P.WORK_ORDER_READ: _ANY,
        P.BUDGET_ALLOCATION_READ: _ANY,
        P.SPEND_READ: _ANY,
        P.CAMPAIGN_CREATE: _ANY,
        P.INCIDENT_OWNERSHIP_RESOLVE: _ANY,
        P.INCIDENT_GEOGRAPHY_ASSIGN: _ANY,
        P.INCIDENT_AUTHORITY_ASSIGN: _ANY,
        P.ESCALATION_READ: _ANY,
        P.AUTHORITY_DASHBOARD_READ: _ANY,
        P.CAMPAIGN_DASHBOARD_READ: _ANY,
    },
    Role.AUDITOR: {
        P.INCIDENT_READ: _ANY,
        P.WORK_ORDER_READ: _ANY,
        P.BUDGET_ALLOCATION_READ: _ANY,
        P.SPEND_READ: _ANY,
        P.REPAIR_COST_READ: _ANY,
        P.AUDIT_LOG_READ: _ANY,
        P.AUTHORITY_DASHBOARD_READ: _ANY,
        P.CAMPAIGN_DASHBOARD_READ: _ANY,
    },
    Role.PLATFORM_ADMINISTRATOR: {
        P.USER_ACCOUNT_READ: _ANY,
        P.USER_ACCOUNT_MANAGE: _ANY,
        P.ROLE_BINDING_MANAGE: _ANY,
        P.CONFIG_READ: _ANY,
        P.CONFIG_MANAGE: _ANY,
        P.SLA_MANAGE: _ANY,
        P.ROAD_OWNERSHIP_MAP_MANAGE: _ANY,
        P.SIGNAL_SOURCE_MANAGE: _ANY,
        P.AUTHORITY_DASHBOARD_READ: _ANY,
        P.CAMPAIGN_DASHBOARD_READ: _ANY,
    },
    Role.DRONE_OPERATOR: {
        P.FLIGHT_REQUEST_READ: Scope.OWN_RECORDS,
        P.FLIGHT_PLAN_SUBMIT: Scope.OWN_RECORDS,
        P.DRONE_IMAGERY_UPLOAD: Scope.OWN_RECORDS,
        P.RAW_IMAGERY_READ: Scope.OWN_RECORDS,
    },
    Role.INFORMATION_OFFICER: {
        P.DPIA_APPROVE: _ANY,
        P.RAW_IMAGERY_ACCESS_GRANT: _ANY,
        P.RAW_IMAGERY_ACCESS_REVOKE: _ANY,
        P.RAW_IMAGERY_ACCESS_LOG_READ: _ANY,
        P.RAW_IMAGERY_READ: _ANY,
    },
    Role.MODEL_REVIEWER: {
        P.DETECTION_MODEL_REVIEW: _ANY,
        P.MODEL_PERFORMANCE_READ: _ANY,
    },
}

ROLE_PERMISSIONS: Mapping[Role, Mapping[Permission, Scope]] = MappingProxyType(
    {role: MappingProxyType(grants) for role, grants in _ROLE_PERMISSIONS.items()}
)


def permissions_of(role: Role) -> Mapping[Permission, Scope]:
    """The permissions ``role`` holds, each with its record scope."""
    return ROLE_PERMISSIONS[Role(role)]


def _check_role_table() -> None:
    missing = set(Role) - set(ROLE_PERMISSIONS)
    if missing:
        raise RuntimeError(f"roles without a permission set: {sorted(missing)}")
    auditor_writes = [p for p in ROLE_PERMISSIONS[Role.AUDITOR] if not p.is_read]
    if auditor_writes:
        raise RuntimeError(f"the Auditor is read-only but holds {sorted(auditor_writes)}")
    for role in AUTHORITY_SCOPED_ROLES:
        widened = [p for p, scope in ROLE_PERMISSIONS[role].items() if scope is not Scope.OWN_AUTHORITY]
        if widened:
            raise RuntimeError(f"{role} must be limited to its own Authority, but holds {sorted(widened)}")


_check_role_table()
