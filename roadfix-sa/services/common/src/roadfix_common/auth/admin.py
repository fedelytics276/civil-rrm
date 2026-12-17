"""Assigning, changing and revoking role bindings (Requirement 17.9).

Only a principal holding ``role_binding:manage`` (the Platform_Administrator) may change
bindings; anyone else is denied and the attempt recorded. Each change is written together
with an Audit_Log entry holding the previous and new role and Authority, in one transaction
(write-before-confirm). The local binding cache is dropped for the user at once; other
service instances pick the change up within their cache TTL (at most 5 minutes).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditRecord, audited_transaction
from roadfix_common.auth.access import AccessControl
from roadfix_common.auth.bindings import BindingResolver
from roadfix_common.auth.permissions import Permission
from roadfix_common.auth.principal import Principal, ResourceRef, RoleBinding

ROLE_BINDING_RECORD_TYPE = "user_role_binding"
USER_ACCOUNT_RECORD_TYPE = "user_account"


class RoleBindingNotFound(LookupError):
    """The user account or role binding does not exist."""


class RoleBindingConflict(ValueError):
    """The binding duplicates an existing one or names an unknown Authority or Contractor."""


@dataclass(frozen=True)
class StoredRoleBinding:
    id: UUID
    user_id: UUID
    binding: RoleBinding


@dataclass(frozen=True)
class UserAccount:
    id: UUID
    subject: str
    display_name: str | None
    is_active: bool
    bindings: tuple[StoredRoleBinding, ...]


def _value(user_id: UUID, binding: RoleBinding) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "role": binding.role.value,
        "authority_id": binding.authority_id,
        "contractor_id": binding.contractor_id,
    }


class RoleAdministration:
    """Audited changes to ``user_role_binding``."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        resolver: BindingResolver | None = None,
    ) -> None:
        self._factory = factory
        self._access = access
        self._resolver = resolver

    def users(self, actor: Principal) -> list[UserAccount]:
        """Every user account with its role bindings, by subject (``user_account:read``)."""
        self._access.authorize(actor, Permission.USER_ACCOUNT_READ, ResourceRef(USER_ACCOUNT_RECORD_TYPE, "*"))
        with self._factory() as session:
            users = session.execute(
                text("SELECT id, subject, display_name, is_active FROM app_user ORDER BY subject, id")
            ).all()
            bindings = session.execute(
                text(
                    "SELECT id, user_id, role, authority_id, contractor_id FROM user_role_binding"
                    " ORDER BY role, authority_id NULLS FIRST, id"
                )
            ).all()
        by_user: dict[UUID, list[StoredRoleBinding]] = {}
        for b in bindings:
            stored = StoredRoleBinding(
                id=b.id,
                user_id=b.user_id,
                binding=RoleBinding(b.role, authority_id=b.authority_id, contractor_id=b.contractor_id),
            )
            by_user.setdefault(b.user_id, []).append(stored)
        return [
            UserAccount(
                id=u.id,
                subject=u.subject,
                display_name=u.display_name,
                is_active=u.is_active,
                bindings=tuple(by_user.get(u.id, ())),
            )
            for u in users
        ]

    def assign(self, actor: Principal, user_id: UUID, binding: RoleBinding) -> StoredRoleBinding:
        self._access.authorize(
            actor, Permission.ROLE_BINDING_MANAGE, ResourceRef(USER_ACCOUNT_RECORD_TYPE, str(user_id))
        )
        try:
            with audited_transaction(self._factory, self._access.audit) as tx:
                subject = self._subject(tx.session, user_id)
                binding_id = tx.session.execute(
                    text(
                        "INSERT INTO user_role_binding (user_id, role, authority_id, contractor_id, granted_by)"
                        " VALUES (:user_id, :role, :authority_id, :contractor_id, :granted_by) RETURNING id"
                    ),
                    {**self._params(user_id, binding), "granted_by": actor.subject},
                ).scalar_one()
                tx.record(
                    AuditRecord(
                        actor=actor.subject,
                        action_type=AuditActionType.CREATE,
                        record_type=ROLE_BINDING_RECORD_TYPE,
                        record_id=str(binding_id),
                        new_value=_value(user_id, binding),
                    )
                )
        except IntegrityError as exc:
            raise RoleBindingConflict("the role binding conflicts with an existing binding or reference") from exc
        self._invalidate(subject)
        return StoredRoleBinding(id=binding_id, user_id=user_id, binding=binding)

    def change(self, actor: Principal, binding_id: UUID, binding: RoleBinding) -> StoredRoleBinding:
        self._access.authorize(
            actor, Permission.ROLE_BINDING_MANAGE, ResourceRef(ROLE_BINDING_RECORD_TYPE, str(binding_id))
        )
        try:
            with audited_transaction(self._factory, self._access.audit) as tx:
                user_id, subject, previous = self._locked_binding(tx.session, binding_id)
                tx.session.execute(
                    text(
                        "UPDATE user_role_binding SET role = :role, authority_id = :authority_id,"
                        " contractor_id = :contractor_id, granted_at = now(), granted_by = :granted_by"
                        " WHERE id = :id"
                    ),
                    {**self._params(user_id, binding), "granted_by": actor.subject, "id": binding_id},
                )
                tx.record(
                    AuditRecord(
                        actor=actor.subject,
                        action_type=AuditActionType.CHANGE,
                        record_type=ROLE_BINDING_RECORD_TYPE,
                        record_id=str(binding_id),
                        previous_value=_value(user_id, previous),
                        new_value=_value(user_id, binding),
                    )
                )
        except IntegrityError as exc:
            raise RoleBindingConflict("the role binding conflicts with an existing binding or reference") from exc
        self._invalidate(subject)
        return StoredRoleBinding(id=binding_id, user_id=user_id, binding=binding)

    def revoke(self, actor: Principal, binding_id: UUID) -> None:
        self._access.authorize(
            actor, Permission.ROLE_BINDING_MANAGE, ResourceRef(ROLE_BINDING_RECORD_TYPE, str(binding_id))
        )
        with audited_transaction(self._factory, self._access.audit) as tx:
            user_id, subject, previous = self._locked_binding(tx.session, binding_id)
            tx.session.execute(text("DELETE FROM user_role_binding WHERE id = :id"), {"id": binding_id})
            tx.record(
                AuditRecord(
                    actor=actor.subject,
                    action_type=AuditActionType.DELETE,
                    record_type=ROLE_BINDING_RECORD_TYPE,
                    record_id=str(binding_id),
                    previous_value=_value(user_id, previous),
                )
            )
        self._invalidate(subject)

    @staticmethod
    def _params(user_id: UUID, binding: RoleBinding) -> dict[str, Any]:
        return {
            "user_id": user_id,
            "role": binding.role.value,
            "authority_id": binding.authority_id,
            "contractor_id": binding.contractor_id,
        }

    @staticmethod
    def _subject(session: Session, user_id: UUID) -> str:
        subject = session.execute(
            text("SELECT subject FROM app_user WHERE id = :id"), {"id": user_id}
        ).scalar_one_or_none()
        if subject is None:
            raise RoleBindingNotFound(f"user account {user_id} does not exist")
        return subject

    @staticmethod
    def _locked_binding(session: Session, binding_id: UUID) -> tuple[UUID, str, RoleBinding]:
        row = session.execute(
            text(
                "SELECT b.user_id, u.subject, b.role, b.authority_id, b.contractor_id"
                " FROM user_role_binding b JOIN app_user u ON u.id = b.user_id"
                " WHERE b.id = :id FOR UPDATE OF b"
            ),
            {"id": binding_id},
        ).one_or_none()
        if row is None:
            raise RoleBindingNotFound(f"role binding {binding_id} does not exist")
        previous = RoleBinding(row.role, authority_id=row.authority_id, contractor_id=row.contractor_id)
        return row.user_id, row.subject, previous

    def _invalidate(self, subject: str) -> None:
        if self._resolver is not None:
            self._resolver.invalidate(subject)
