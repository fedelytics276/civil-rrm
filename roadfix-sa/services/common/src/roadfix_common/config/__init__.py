"""Per-Authority configuration without code changes (Requirements 18, 8.8, 9.2, 9.9, 20.14,
24.15, 24.16, 27.13, 28.10).

* :mod:`~roadfix_common.config.fields`: each value's allowed range and Platform default.
* :func:`validate_change` / :func:`resolve`: pure whole-change validation and defaulting.
* :class:`AuthorityConfigService`: audited saves by the Platform_Administrator.
* :func:`config_in_force` / :func:`snapshot_incident`: the configuration in force when an
  Incident or Work_Order was created, copied onto the record.
* :func:`routing_status` / :func:`routing_blocked_authorities`: Authorities missing the
  acknowledgement SLA or Low repair SLA, to which routing is blocked.
* :func:`create_config_router`: the Platform_Administrator endpoints.

The database side is Alembic revision ``0003`` in ``db/migrations``.
"""

from roadfix_common.config.api import AuthorityConfigOut, RoutingStatusOut, create_config_router
from roadfix_common.config.fields import (
    CONFIG_FIELDS,
    DEFAULT_RISK_WEIGHTS,
    RANGE_FIELDS,
    ROUTING_REQUIRED_FIELDS,
    SLA_FIELDS,
    RangeField,
    RiskFactor,
    repair_sla_field,
)
from roadfix_common.config.service import (
    AUTHORITY_CONFIG_RECORD_TYPE,
    CONFIG_REJECTED_MESSAGE,
    AuthorityConfigService,
    AuthorityNotFound,
    MissingValue,
    RoutingStatus,
    StoredConfig,
    config_in_force,
    load_config,
    routing_blocked_authorities,
    routing_status,
    snapshot_incident,
)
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

__all__ = [
    "AUTHORITY_CONFIG_RECORD_TYPE",
    "CONFIG_FIELDS",
    "CONFIG_REJECTED_MESSAGE",
    "DEFAULT_RISK_WEIGHTS",
    "RANGE_FIELDS",
    "ROUTING_REQUIRED_FIELDS",
    "SLA_FIELDS",
    "AuthorityConfigOut",
    "AuthorityConfigService",
    "AuthorityConfigValues",
    "AuthorityNotFound",
    "ConfigSnapshot",
    "ConfigValidationError",
    "EffectiveConfig",
    "FieldError",
    "MissingValue",
    "RangeField",
    "RiskFactor",
    "RoutingStatus",
    "RoutingStatusOut",
    "StoredConfig",
    "changed_values",
    "config_in_force",
    "create_config_router",
    "load_config",
    "repair_sla_field",
    "resolve",
    "routing_blocked_authorities",
    "routing_status",
    "snapshot_incident",
    "validate_change",
]
