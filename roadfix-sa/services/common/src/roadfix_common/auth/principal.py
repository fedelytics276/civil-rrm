"""The authenticated user, the records they ask for, and the access decision.

A :class:`Principal` holds one or more :class:`RoleBinding` rows (``user_role_binding``). A
request is allowed when at least one binding's role holds the permission and the binding's
scope covers the record's :class:`ResourceScope`. The decision is pure, so it can be used
outside FastAPI (workers, list-query filters) and is the core of Property 24.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from roadfix_common.auth.permissions import AUTHORITY_SCOPED_ROLES, Permission, Scope, permissions_of
from roadfix_common.domain.enums import Role


@dataclass(frozen=True)
class RoleBinding:
    """One role held by a user, with the Authority or Contractor it is limited to."""

    role: Role
    authority_id: str | None = None
    contractor_id: UUID | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "role", Role(self.role))
        if self.role in AUTHORITY_SCOPED_ROLES and not self.authority_id:
            raise ValueError(f"a {self.role} binding must name an Authority")
        if (self.role is Role.CONTRACTOR) != (self.contractor_id is not None):
            raise ValueError("a contractor binding, and only a contractor binding, names a Contractor")


PUBLIC_REPORTER_BINDING = RoleBinding(Role.PUBLIC_REPORTER)


@dataclass(frozen=True)
class ResourceScope:
    """The attributes of a record that decide who may see or change it.

    ``authority_id`` is the Authority the record belongs to (an Incident's assigned Authority,
    a Work_Order's or Budget_Allocation's Authority). For a record not yet assigned, the
    calling service passes the Authority responsible for it (for example the Authority whose
    remote verification queue holds a Candidate_Incident), or ``None``, in which case only
    roles with cross-Authority scope are allowed. ``owners`` are the OIDC subjects the record
    names (reporter of a Report, Drone_Operators offered or assigned a Flight_Request).
    """

    authority_id: str | None = None
    contractor_id: UUID | None = None
    owners: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "owners", frozenset(self.owners))


UNSCOPED = ResourceScope()


@dataclass(frozen=True)
class ResourceRef:
    """A record named in an access request, for the decision and the Audit_Log entry."""

    record_type: str
    record_id: str
    scope: ResourceScope = UNSCOPED


class DenialReason(StrEnum):
    """Why a request was denied; recorded in the Audit_Log, never returned to the caller."""

    OUTSIDE_ROLE_PERMISSIONS = "outside role permission set"
    OUTSIDE_AUTHORITY_SCOPE = "outside Authority scope"
    OUTSIDE_CONTRACTOR_SCOPE = "outside Contractor scope"
    NOT_RECORD_OWNER = "record does not name the user"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: DenialReason | None = None

    def __bool__(self) -> bool:
        return self.allowed


ALLOW = Decision(True)


@dataclass(frozen=True)
class Principal:
    """An authenticated user and the role bindings in force for this request."""

    subject: str
    """OIDC subject; the account identifier recorded as Audit_Log actor."""
    bindings: tuple[RoleBinding, ...]
    user_id: UUID | None = None
    """``app_user.id``; ``None`` for a public reporter without a staff account."""
    mfa: bool = False
    """Whether the sign-in that issued the token passed multi-factor authentication."""
    _roles: frozenset[Role] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.bindings:
            raise ValueError("a principal holds at least one role binding")
        object.__setattr__(self, "bindings", tuple(self.bindings))
        object.__setattr__(self, "_roles", frozenset(b.role for b in self.bindings))

    @property
    def roles(self) -> frozenset[Role]:
        return self._roles

    @property
    def requires_mfa(self) -> bool:
        """Any role other than public reporter requires MFA (Requirement 17.4)."""
        return any(role.requires_mfa for role in self._roles)

    def has_role(self, role: Role) -> bool:
        return Role(role) in self._roles

    def holds(self, permission: Permission) -> bool:
        """Whether any binding's role holds ``permission`` for at least some records."""
        return any(permission in permissions_of(b.role) for b in self.bindings)

    def decide(self, permission: Permission, scope: ResourceScope | None = None) -> Decision:
        """Allow if a binding holds ``permission`` with a scope covering ``scope``.

        ``scope=None`` asks only whether the role permission set includes ``permission``
        (an endpoint-level check before any record is loaded).
        """
        reasons: list[DenialReason] = []
        for binding in self.bindings:
            granted = permissions_of(binding.role).get(permission)
            if granted is None:
                continue
            if scope is None:
                return ALLOW
            reason = self._scope_denial(binding, granted, scope)
            if reason is None:
                return ALLOW
            reasons.append(reason)
        return Decision(False, reasons[0] if reasons else DenialReason.OUTSIDE_ROLE_PERMISSIONS)

    def authority_filter(self, permission: Permission) -> frozenset[str] | None:
        """Authorities whose records ``permission`` covers, for filtering list queries.

        ``None`` means every Authority; an empty set means none (the caller must then also
        apply :meth:`decide` for Contractor- or owner-scoped grants).
        """
        authorities: set[str] = set()
        for binding in self.bindings:
            granted = permissions_of(binding.role).get(permission)
            if granted is Scope.ANY:
                return None
            if granted is Scope.OWN_AUTHORITY and binding.authority_id:
                authorities.add(binding.authority_id)
        return frozenset(authorities)

    def _scope_denial(self, binding: RoleBinding, granted: Scope, scope: ResourceScope) -> DenialReason | None:
        match granted:
            case Scope.ANY:
                return None
            case Scope.OWN_AUTHORITY:
                if scope.authority_id is not None and scope.authority_id == binding.authority_id:
                    return None
                return DenialReason.OUTSIDE_AUTHORITY_SCOPE
            case Scope.OWN_CONTRACTOR:
                if scope.contractor_id is not None and scope.contractor_id == binding.contractor_id:
                    return None
                return DenialReason.OUTSIDE_CONTRACTOR_SCOPE
            case Scope.OWN_RECORDS:
                return None if self.subject in scope.owners else DenialReason.NOT_RECORD_OWNER
        return DenialReason.OUTSIDE_ROLE_PERMISSIONS  # pragma: no cover - exhaustive match


def principal_for(
    subject: str,
    bindings: Iterable[RoleBinding],
    *,
    user_id: UUID | None = None,
    mfa: bool = False,
) -> Principal:
    """A principal; a user with no role bindings acts as a public reporter."""
    held = tuple(bindings) or (PUBLIC_REPORTER_BINDING,)
    return Principal(subject=subject, bindings=held, user_id=user_id, mfa=mfa)
