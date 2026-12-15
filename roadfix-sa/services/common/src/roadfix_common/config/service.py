"""Saving, reading and snapshotting per-Authority configuration (Requirement 18).

Storage: ``authority_config`` holds each Authority's current configured values (NULL = Platform
default) and ``authority_config_version`` every saved configuration with the time it took
effect (Alembic revisions ``0001`` and ``0003``).

* :meth:`AuthorityConfigService.save` validates the whole change, then writes the new values,
  a new version and an Audit_Log entry with the previous and new value of each changed value
  in one transaction (write-before-confirm, 18.4, 24.16). A rejected change leaves every value
  unchanged (18.3) and is recorded in the Audit_Log as a rejected attempt (27.13).
* A saved change takes effect at once: :func:`config_in_force` reads the database on every
  call, so every Incident and Work_Order created after the save is confirmed gets the new
  values, well inside the 5 minutes of Requirement 18.2.
* :func:`config_in_force` with the creation time of an Incident or Work_Order returns the
  configuration that was in force then; :func:`snapshot_incident` copies it onto the Incident,
  and the Work_Order_Service stores the same :class:`ConfigSnapshot` on each Work_Order, so
  later changes never alter open records (18.5).
* :func:`routing_status` and :meth:`AuthorityConfigService.routing_blocked` report Authorities
  missing the acknowledgement SLA or Low repair SLA, to which the Routing_Engine must not assign
  Incidents (18.7).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditActionType, AuditedTransaction, AuditError, AuditRecord, audited_transaction
from roadfix_common.audit.canonical import canonical_json
from roadfix_common.auth.access import AccessControl
from roadfix_common.auth.permissions import Permission
from roadfix_common.auth.principal import Principal, ResourceRef, ResourceScope
from roadfix_common.clock import Clock
from roadfix_common.config.fields import RANGE_FIELDS, ROUTING_REQUIRED_FIELDS, SLA_FIELDS, label_of
from roadfix_common.config.values import (
    AuthorityConfigValues,
    ConfigSnapshot,
    ConfigValidationError,
    EffectiveConfig,
    FieldError,
    changed_values,
    resolve,
    validate_change,
)

logger = logging.getLogger(__name__)

Bind = Session | Connection

AUTHORITY_CONFIG_RECORD_TYPE = "authority_config"
CONFIG_REJECTED_MESSAGE = "The configuration change was rejected and no value was changed."

_COLUMNS = tuple(AuthorityConfigValues.model_fields)


class AuthorityNotFound(LookupError):
    """The Authority does not exist."""


@dataclass(frozen=True)
class MissingValue:
    field: str
    label: str
    allowed_range: str


@dataclass(frozen=True)
class RoutingStatus:
    """Whether the Routing_Engine may assign Incidents to an Authority (Requirement 18.7)."""

    authority_id: str
    missing: tuple[MissingValue, ...]

    @property
    def blocked(self) -> bool:
        return bool(self.missing)


@dataclass(frozen=True)
class StoredConfig:
    """An Authority's saved configuration and the configuration that applies."""

    authority_id: str
    version: int
    values: AuthorityConfigValues
    effective: EffectiveConfig
    updated_at: datetime | None
    updated_by: str | None

    @property
    def routing(self) -> RoutingStatus:
        return _routing(self.authority_id, self.effective.missing)


def _routing(authority_id: str, missing: tuple[str, ...]) -> RoutingStatus:
    return RoutingStatus(
        authority_id=authority_id,
        missing=tuple(MissingValue(n, RANGE_FIELDS[n].label, RANGE_FIELDS[n].allowed_range()) for n in missing),
    )


# --- Reads usable by any service ---------------------------------------------------------------


def _values_from_row(row: Mapping[str, Any]) -> AuthorityConfigValues:
    return AuthorityConfigValues.model_validate({name: row[name] for name in _COLUMNS})


def _authority_exists(bind: Bind, authority_id: str) -> bool:
    return bind.execute(text("SELECT 1 FROM authority WHERE id = :id"), {"id": authority_id}).first() is not None


def load_config(bind: Bind, authority_id: str, *, for_update: bool = False) -> StoredConfig:
    """The current configuration of ``authority_id``; raises :class:`AuthorityNotFound`."""
    lock = " FOR UPDATE" if for_update else ""
    row = bind.execute(
        text(f"SELECT {', '.join(_COLUMNS)}, version, updated_at, updated_by FROM authority_config WHERE authority_id = :id{lock}"),
        {"id": authority_id},
    ).mappings().one_or_none()
    if row is None:
        if not _authority_exists(bind, authority_id):
            raise AuthorityNotFound(f"Authority {authority_id} does not exist")
        values = AuthorityConfigValues()
        return StoredConfig(authority_id, 0, values, resolve(values), None, None)
    values = _values_from_row(row)
    return StoredConfig(authority_id, row["version"], values, resolve(values), row["updated_at"], row["updated_by"])


def config_in_force(bind: Bind, authority_id: str, at: datetime) -> ConfigSnapshot:
    """The configuration of ``authority_id`` in force at ``at`` (Requirements 18.2, 18.5).

    Pass the creation time of an Incident or Work_Order to get the values that apply to it
    for as long as it is open. Unconfigured values take the Platform defaults.
    """
    row = bind.execute(
        text(
            "SELECT version, effective_from, config_values FROM authority_config_version"
            " WHERE authority_id = :id AND effective_from <= :at"
            " ORDER BY effective_from DESC, version DESC LIMIT 1"
        ),
        {"id": authority_id, "at": at},
    ).one_or_none()
    if row is None:
        if not _authority_exists(bind, authority_id):
            raise AuthorityNotFound(f"Authority {authority_id} does not exist")
        values, version, effective_from = AuthorityConfigValues(), 0, None
    else:
        values = AuthorityConfigValues.model_validate(row.config_values)
        version, effective_from = row.version, row.effective_from
    effective = resolve(values)
    return ConfigSnapshot(
        **effective.model_dump(), authority_id=authority_id, version=version, effective_from=effective_from
    )


def snapshot_incident(bind: Bind, incident_id: Any, *, onboarded_at: datetime | None = None) -> ConfigSnapshot | None:
    """Copy the configuration in force at the Incident's creation onto the Incident (18.5).

    Uses the Incident's owning Authority and ``created_at``. Returns ``None`` while the
    Incident has no Authority. A snapshot already taken is kept and returned unchanged, so a
    later configuration change never alters it. Runs in the caller's transaction.

    ``onboarded_at`` is for assignment: routing to an Authority is blocked until it has saved
    the acknowledgement SLA and Low repair SLA (18.7), so an Incident created before the
    Authority was onboarded would get a snapshot without them. If the configuration in force
    at creation is missing either value, the configuration in force at ``onboarded_at`` (the
    assignment time) is copied instead.
    """
    row = bind.execute(
        text("SELECT authority_id, created_at, config_snapshot FROM incident WHERE id = :id FOR UPDATE"),
        {"id": incident_id},
    ).one_or_none()
    if row is None:
        raise LookupError(f"Incident {incident_id} does not exist")
    if row.config_snapshot is not None:
        return ConfigSnapshot.model_validate(row.config_snapshot)
    if row.authority_id is None:
        return None
    snapshot = config_in_force(bind, row.authority_id, row.created_at)
    if snapshot.missing and onboarded_at is not None and onboarded_at > row.created_at:
        snapshot = config_in_force(bind, row.authority_id, onboarded_at)
    bind.execute(
        text("UPDATE incident SET config_snapshot = CAST(:snapshot AS jsonb) WHERE id = :id"),
        {"snapshot": snapshot.model_dump_json(), "id": incident_id},
    )
    return snapshot


def routing_status(bind: Bind, authority_id: str) -> RoutingStatus:
    """Whether routing to ``authority_id`` is blocked, and by which missing values (18.7)."""
    return load_config(bind, authority_id).routing


def routing_blocked_authorities(bind: Bind) -> list[RoutingStatus]:
    """Every Authority missing the acknowledgement SLA or Low repair SLA, by Authority id."""
    rows = bind.execute(
        text(
            f"SELECT a.id, {', '.join(f'c.{n}' for n in ROUTING_REQUIRED_FIELDS)}"
            " FROM authority a LEFT JOIN authority_config c ON c.authority_id = a.id"
            f" WHERE {' OR '.join(f'c.{n} IS NULL' for n in ROUTING_REQUIRED_FIELDS)}"
            " ORDER BY a.id"
        )
    ).mappings()
    return [_routing(row["id"], tuple(n for n in ROUTING_REQUIRED_FIELDS if row[n] is None)) for row in rows]


# --- Platform_Administrator functions ----------------------------------------------------------


class _NoChange(Exception):
    """Internal: the change matches the saved values, so nothing is written."""


def _jsonable(value: Any) -> Any:
    """The attempted value as JSON for a rejected-attempt entry; anything odd becomes text."""
    if value is None or isinstance(value, str | bool | int):
        return value
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    try:
        canonical_json(value)
    except (TypeError, ValueError):
        return repr(value)
    return value


class AuthorityConfigService:
    """Platform_Administrator reads and audited changes of per-Authority configuration."""

    def __init__(self, factory: sessionmaker[Session], access: AccessControl) -> None:
        self._factory = factory
        self._access = access

    @property
    def clock(self) -> Clock:
        """The Audit_Log's clock, which also stamps when a saved change takes effect."""
        return self._access.audit.clock

    @staticmethod
    def _resource(authority_id: str) -> ResourceRef:
        return ResourceRef(AUTHORITY_CONFIG_RECORD_TYPE, authority_id, ResourceScope(authority_id=authority_id))

    def get(self, principal: Principal, authority_id: str) -> StoredConfig:
        self._access.authorize(principal, Permission.CONFIG_READ, self._resource(authority_id))
        with self._factory() as session:
            return load_config(session, authority_id)

    def routing_blocked(self, principal: Principal) -> list[RoutingStatus]:
        """Authorities routing is blocked for, with the missing values (18.7)."""
        self._access.authorize(principal, Permission.CONFIG_READ, ResourceRef(AUTHORITY_CONFIG_RECORD_TYPE, "*"))
        with self._factory() as session:
            return routing_blocked_authorities(session)

    def save(self, principal: Principal, authority_id: str, change: Mapping[str, Any]) -> StoredConfig:
        """Apply ``change`` as a whole, or reject it and keep every previous value.

        Raises :class:`ConfigValidationError` (each failing value with its allowed range),
        :class:`AuthorityNotFound`, :class:`~roadfix_common.auth.AccessDenied` or
        :class:`~roadfix_common.audit.AuditWriteError` (nothing saved). Changing an SLA value
        needs ``sla:manage`` as well as ``config:manage``.
        """
        resource = self._resource(authority_id)
        self._access.authorize(principal, Permission.CONFIG_MANAGE, resource)
        if SLA_FIELDS & change.keys():
            self._access.authorize(principal, Permission.SLA_MANAGE, resource)
        try:
            with audited_transaction(self._factory, self._access.audit) as tx:
                return self._apply(tx, principal, authority_id, change)
        except _NoChange as unchanged:
            return unchanged.args[0]
        except ConfigValidationError as rejected:
            self._record_rejection(principal, authority_id, change, rejected.errors)
            raise

    def _apply(
        self, tx: AuditedTransaction, principal: Principal, authority_id: str, change: Mapping[str, Any]
    ) -> StoredConfig:
        session = tx.session
        if not _authority_exists(session, authority_id):
            raise AuthorityNotFound(f"Authority {authority_id} does not exist")
        session.execute(
            text("INSERT INTO authority_config (authority_id) VALUES (:id) ON CONFLICT (authority_id) DO NOTHING"),
            {"id": authority_id},
        )
        current = load_config(session, authority_id, for_update=True)
        new_values = validate_change(current.values, change)
        previous, new = changed_values(current.values, new_values)
        if not new:
            raise _NoChange(current)

        saved_at = self.clock.now()
        version = current.version + 1
        stored = new_values.model_dump(mode="json")
        session.execute(
            text(
                "UPDATE authority_config SET "
                + ", ".join(f"{n} = :{n}" for n in _COLUMNS if n != "risk_weights")
                + ", risk_weights = CAST(:risk_weights AS jsonb), version = :version,"
                " updated_at = :saved_at, updated_by = :actor WHERE authority_id = :id"
            ),
            {
                **{n: getattr(new_values, n) for n in _COLUMNS if n != "risk_weights"},
                "risk_weights": None if new_values.risk_weights is None else canonical_json(stored["risk_weights"]),
                "version": version,
                "saved_at": saved_at,
                "actor": principal.subject,
                "id": authority_id,
            },
        )
        session.execute(
            text(
                "INSERT INTO authority_config_version (authority_id, version, effective_from, saved_by, config_values)"
                " VALUES (:id, :version, :saved_at, :actor, CAST(:config_values AS jsonb))"
            ),
            {
                "id": authority_id,
                "version": version,
                "saved_at": saved_at,
                "actor": principal.subject,
                "config_values": canonical_json(stored),
            },
        )
        tx.record(
            AuditRecord(
                actor=principal.subject,
                action_type=AuditActionType.CHANGE,
                record_type=AUTHORITY_CONFIG_RECORD_TYPE,
                record_id=authority_id,
                previous_value={"authority_id": authority_id, "version": current.version, "values": previous},
                new_value={
                    "authority_id": authority_id,
                    "version": version,
                    "saved_at": saved_at,
                    "values": new,
                },
            )
        )
        return StoredConfig(authority_id, version, new_values, resolve(new_values), saved_at, principal.subject)

    def _record_rejection(
        self, principal: Principal, authority_id: str, change: Mapping[str, Any], errors: tuple[FieldError, ...]
    ) -> None:
        """Record the rejected change (27.13). A failed write is logged; the change stays rejected."""
        record = AuditRecord(
            actor=principal.subject,
            action_type=AuditActionType.REJECTED_ATTEMPT,
            record_type=AUTHORITY_CONFIG_RECORD_TYPE,
            record_id=authority_id,
            new_value={
                "authority_id": authority_id,
                "attempted_values": {str(k): _jsonable(v) for k, v in change.items()},
                "errors": [
                    {"field": e.field, "label": e.label or label_of(e.field), "message": e.message} for e in errors
                ],
            },
        )
        try:
            with self._factory() as session, session.begin():
                self._access.audit.append(session, record)
        except (AuditError, SQLAlchemyError, TypeError, ValueError):
            logger.exception("could not record rejected configuration change for %s by %s", authority_id, principal.subject)
