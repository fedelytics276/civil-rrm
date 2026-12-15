"""Deny, return nothing, record: the authorisation contract (Requirements 15.5, 16.8, 17.7).

:meth:`AccessControl.authorize` is called before a service reads record content into a
response or changes the record. On denial it appends a ``rejected attempt`` entry to the
Audit_Log in its own transaction (so it survives the rollback of the request's work) and
raises :class:`AccessDenied`, whose response body is a fixed message with no record content.
"""

from __future__ import annotations

import logging

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditError, AuditLog, AuditRecord
from roadfix_common.auth.errors import AccessDenied
from roadfix_common.auth.permissions import Permission
from roadfix_common.auth.principal import Decision, DenialReason, Principal, ResourceRef

logger = logging.getLogger(__name__)

ACCESS_DENIED_DETAIL = "denied"


class AccessControl:
    """Authorises principals and records every denial in the Audit_Log."""

    def __init__(self, factory: sessionmaker[Session], audit: AuditLog) -> None:
        self._factory = factory
        self.audit = audit

    def authorize(self, principal: Principal, permission: Permission, resource: ResourceRef) -> None:
        """Allow, or record the denied attempt and raise :class:`AccessDenied`.

        ``resource.scope`` decides Authority, Contractor and owner scoping; pass the record's
        attributes, loaded without returning them to the caller.
        """
        decision = principal.decide(permission, resource.scope)
        if not decision:
            self.deny(principal, permission, resource, decision)

    def require(self, principal: Principal, permission: Permission, resource: ResourceRef) -> None:
        """Allow if the role permission set includes ``permission`` for any records.

        For endpoint-level checks before a record is loaded; follow with :meth:`authorize`
        once the record's scope is known.
        """
        decision = principal.decide(permission, None)
        if not decision:
            self.deny(principal, permission, resource, decision)

    def deny(self, principal: Principal, permission: Permission, resource: ResourceRef, decision: Decision) -> None:
        reason = decision.reason or DenialReason.OUTSIDE_ROLE_PERMISSIONS
        self.record_denial(principal, permission, resource, reason)
        raise AccessDenied(reason)

    def record_denial(
        self, principal: Principal, permission: Permission, resource: ResourceRef, reason: DenialReason
    ) -> None:
        """Append the denied attempt. A failed write is logged; the request is denied anyway."""
        record = AuditRecord(
            actor=principal.subject,
            action_type=AuditActionType.REJECTED_ATTEMPT,
            record_type=resource.record_type,
            record_id=resource.record_id,
            new_value={
                "access": ACCESS_DENIED_DETAIL,
                "attempted_permission": permission.value,
                "reason": reason.value,
                "roles": sorted(role.value for role in principal.roles),
            },
        )
        try:
            with self._factory() as session, session.begin():
                self.audit.append(session, record)
        except (AuditError, SQLAlchemyError):
            logger.exception(
                "could not record denied %s on %s %s by %s",
                permission.value,
                resource.record_type,
                resource.record_id,
                principal.subject,
            )
