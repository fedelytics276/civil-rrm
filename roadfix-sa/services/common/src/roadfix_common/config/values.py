"""Configured values, whole-change validation and resolution with Platform defaults.

These functions are pure, so routing, SLA, dedup and fusion code can use them without a
database, and Property 44 can test them directly:

* :func:`validate_change` checks every value of a change against its allowed range and the
  cross-field rules, and either returns the new configured values or raises
  :class:`ConfigValidationError` listing every failing value with its allowed range. Nothing
  of a failing change is applied (Requirement 18.3).
* :func:`resolve` fills unconfigured values with the Platform defaults (18.6, 9.2) and reports
  the mandatory values that are missing, which block routing (18.7).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, PlainSerializer

from roadfix_common.config.fields import (
    AUTO_VERIFICATION_FIELD,
    AUTO_VERIFY_THRESHOLD,
    CONFIG_FIELDS,
    DEFAULT_AUTO_VERIFICATION,
    DEFAULT_RISK_WEIGHTS,
    RANGE_FIELDS,
    REVIEW_THRESHOLD,
    RISK_WEIGHT_MAX,
    RISK_WEIGHT_MIN,
    RISK_WEIGHTS_FIELD,
    RISK_WEIGHTS_LABEL,
    ROUTING_REQUIRED_FIELDS,
    SLA_FIELDS,
    RangeField,
    RiskFactor,
    label_of,
    repair_sla_field,
)
from roadfix_common.domain.enums import Severity

ConfigDecimal = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]
"""A decimal value, written as a JSON number rather than a string."""


class AuthorityConfigValues(BaseModel):
    """The values an Authority has configured; ``None`` means not configured."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    acknowledgement_sla_hours: int | None = None
    repair_sla_low_hours: int | None = None
    repair_sla_medium_hours: int | None = None
    repair_sla_high_hours: int | None = None
    repair_sla_critical_hours: int | None = None
    merge_distance_m: ConfigDecimal | None = None
    inspection_sample_rate_pct: ConfigDecimal | None = None
    warranty_period_months: int | None = None
    risk_weights: dict[RiskFactor, int] | None = None
    proximity_distance_m: int | None = None
    signal_source_rate_limit_per_s: int | None = None
    review_threshold: int | None = None
    auto_verify_threshold: int | None = None
    auto_verification_enabled: bool | None = None
    waiting_period_days: int | None = None
    expiry_period_days: int | None = None
    detection_gap_fraction_pct: ConfigDecimal | None = None
    raw_imagery_retention_days: int | None = None


class EffectiveConfig(BaseModel):
    """The configuration that applies: configured values, else the Platform defaults.

    ``acknowledgement_sla_hours`` and ``repair_sla_low_hours`` have no default and stay
    ``None`` until configured; ``missing`` then names them and routing is blocked (18.7).
    """

    model_config = ConfigDict(frozen=True)

    acknowledgement_sla_hours: int | None
    repair_sla_low_hours: int | None
    repair_sla_medium_hours: int
    repair_sla_high_hours: int
    repair_sla_critical_hours: int
    merge_distance_m: ConfigDecimal
    inspection_sample_rate_pct: ConfigDecimal
    warranty_period_months: int
    risk_weights: dict[RiskFactor, int]
    proximity_distance_m: int
    signal_source_rate_limit_per_s: int
    review_threshold: int
    auto_verify_threshold: int
    auto_verification_enabled: bool
    waiting_period_days: int
    expiry_period_days: int
    detection_gap_fraction_pct: ConfigDecimal
    raw_imagery_retention_days: int
    defaulted: tuple[str, ...]
    """Values taken from the Platform defaults."""
    missing: tuple[str, ...]
    """Mandatory values that are not configured."""

    @property
    def routing_blocked(self) -> bool:
        return bool(self.missing)

    def repair_sla_hours(self, severity: Severity) -> int | None:
        return getattr(self, repair_sla_field(severity))


class ConfigSnapshot(EffectiveConfig):
    """The configuration in force for an Authority at one moment, copied onto a record.

    ``version`` 0 (with ``effective_from`` ``None``) means the Authority had never saved a
    configuration, so only Platform defaults applied.
    """

    authority_id: str
    version: int
    effective_from: datetime | None


@dataclass(frozen=True)
class FieldError:
    """One failing value of a configuration change."""

    field: str
    label: str
    message: str
    allowed_range: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {"field": self.field, "label": self.label, "message": self.message, "allowed_range": self.allowed_range}


class ConfigValidationError(ValueError):
    """The whole configuration change was rejected; ``errors`` names each failing value."""

    def __init__(self, errors: list[FieldError] | tuple[FieldError, ...]) -> None:
        self.errors = tuple(errors)
        super().__init__("; ".join(e.message for e in self.errors))


def _check_model_fields() -> None:
    names = set(AuthorityConfigValues.model_fields)
    if names != CONFIG_FIELDS:
        raise RuntimeError(f"configuration fields out of step: {sorted(names ^ CONFIG_FIELDS)}")


_check_model_fields()


# --- Validation ---------------------------------------------------------------------------------


def _shown(value: Any) -> str:
    return "nothing" if value is None else repr(value)


def _as_decimal(raw: Any) -> Decimal | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float | Decimal):
        return None
    try:
        number = Decimal(repr(raw)) if isinstance(raw, float) else Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _parse_range(spec: RangeField, raw: Any) -> tuple[int | Decimal | None, FieldError | None]:
    allowed = spec.allowed_range()
    number = _as_decimal(raw)
    if number is None:
        return None, FieldError(spec.name, spec.label, f"{spec.label} must be a number from {allowed}", allowed)
    if not spec.minimum <= number <= spec.maximum:
        return None, FieldError(
            spec.name, spec.label, f"{spec.label} {_shown(raw)} is outside the allowed range {allowed}", allowed
        )
    if spec.decimals == 0:
        if number != number.to_integral_value():
            return None, FieldError(
                spec.name, spec.label, f"{spec.label} must be a whole number from {allowed}", allowed
            )
        return int(number), None
    step = Decimal(1).scaleb(-spec.decimals)
    if number != number.quantize(step):
        return None, FieldError(
            spec.name,
            spec.label,
            f"{spec.label} may have at most {spec.decimals} decimal places, within {allowed}",
            allowed,
        )
    return number.quantize(step), None


def _parse_risk_weights(raw: Any) -> tuple[dict[RiskFactor, int] | None, list[FieldError]]:
    allowed = f"{RISK_WEIGHT_MIN} to {RISK_WEIGHT_MAX}"
    factors = ", ".join(f.value for f in RiskFactor)
    if not isinstance(raw, Mapping):
        return None, [
            FieldError(
                RISK_WEIGHTS_FIELD,
                RISK_WEIGHTS_LABEL,
                f"Risk_Score factor weights must give a weight from {allowed} for each factor: {factors}",
                allowed,
            )
        ]
    errors: list[FieldError] = []
    weights: dict[RiskFactor, int] = {}
    known = {f.value for f in RiskFactor}
    for key in sorted(set(map(str, raw)) - known):
        errors.append(
            FieldError(
                f"{RISK_WEIGHTS_FIELD}.{key}",
                RISK_WEIGHTS_LABEL,
                f"{key!r} is not a Risk_Score factor; the factors are {factors}",
            )
        )
    for factor in RiskFactor:
        field = f"{RISK_WEIGHTS_FIELD}.{factor.value}"
        label = f"{RISK_WEIGHTS_LABEL} for {factor.value}"
        if factor.value not in raw:
            errors.append(FieldError(field, label, f"{label} is missing; enter a value from {allowed}", allowed))
            continue
        value = raw[factor.value]
        number = _as_decimal(value)
        if number is None or not RISK_WEIGHT_MIN <= number <= RISK_WEIGHT_MAX:
            errors.append(FieldError(field, label, f"{label} {_shown(value)} is outside the allowed range {allowed}", allowed))
        elif number != number.to_integral_value():
            errors.append(FieldError(field, label, f"{label} must be a whole number from {allowed}", allowed))
        else:
            weights[factor] = int(number)
    if not errors and not any(weights.values()):
        errors.append(
            FieldError(
                RISK_WEIGHTS_FIELD,
                RISK_WEIGHTS_LABEL,
                f"at least one Risk_Score factor weight must be above 0 (each weight {allowed})",
                allowed,
            )
        )
    return (None if errors else weights), errors


def _ordered_keys(change: Mapping[str, Any]) -> list[str]:
    order = list(AuthorityConfigValues.model_fields)
    known = [k for k in order if k in change]
    unknown = sorted(str(k) for k in change if k not in CONFIG_FIELDS)
    return known + unknown


def validate_change(current: AuthorityConfigValues, change: Mapping[str, Any]) -> AuthorityConfigValues:
    """The configured values after applying ``change`` to ``current``, if every value is valid.

    ``change`` maps value names to new values; ``None`` clears a value so the Platform default
    applies. All values are checked before anything is applied; any failure raises
    :class:`ConfigValidationError` naming every failing value and its allowed range, and
    ``current`` stays in force (Requirements 18.3, 9.9, 20.14, 24.15, 27.13, 28.10).

    A change to any SLA value must leave the acknowledgement SLA and the Low repair SLA set
    (Requirement 8.8). The auto-verify threshold must be above the review threshold, using
    the Platform default for whichever is not configured (24.10).
    """
    errors: list[FieldError] = []
    updates: dict[str, Any] = {}
    failed: set[str] = set()
    for key in _ordered_keys(change):
        raw = change[key]
        if key not in CONFIG_FIELDS:
            errors.append(FieldError(key, key, f"{key!r} is not a configuration value"))
        elif raw is None:
            updates[key] = None
        elif key in RANGE_FIELDS:
            value, error = _parse_range(RANGE_FIELDS[key], raw)
            if error is None:
                updates[key] = value
            else:
                errors.append(error)
                failed.add(key)
        elif key == RISK_WEIGHTS_FIELD:
            weights, weight_errors = _parse_risk_weights(raw)
            errors.extend(weight_errors)
            if not weight_errors:
                updates[key] = weights
        elif not isinstance(raw, bool):
            errors.append(FieldError(key, label_of(key), "auto-verification must be true or false"))
        else:
            updates[key] = raw

    # Cross-field rules use only values that parsed, so each failing value is reported once.
    new = current.model_copy(update=updates)
    if not failed & {REVIEW_THRESHOLD, AUTO_VERIFY_THRESHOLD}:
        errors.extend(_threshold_errors(new, change))
    if SLA_FIELDS & change.keys():
        for name in ROUTING_REQUIRED_FIELDS:
            if name not in failed and getattr(new, name) is None:
                spec = RANGE_FIELDS[name]
                errors.append(
                    FieldError(
                        name,
                        spec.label,
                        f"{spec.label} is required; enter a value from {spec.allowed_range()}",
                        spec.allowed_range(),
                    )
                )
    if errors:
        raise ConfigValidationError(errors)
    return new


def _threshold_errors(new: AuthorityConfigValues, change: Mapping[str, Any]) -> list[FieldError]:
    review_spec = RANGE_FIELDS[REVIEW_THRESHOLD]
    auto_spec = RANGE_FIELDS[AUTO_VERIFY_THRESHOLD]
    review = new.review_threshold if new.review_threshold is not None else review_spec.default
    auto = new.auto_verify_threshold if new.auto_verify_threshold is not None else auto_spec.default
    assert review is not None and auto is not None
    if auto > review:
        return []
    if AUTO_VERIFY_THRESHOLD in change or REVIEW_THRESHOLD not in change:
        allowed = auto_spec.allowed_range(minimum=review + 1)
        return [
            FieldError(
                AUTO_VERIFY_THRESHOLD,
                auto_spec.label,
                f"{auto_spec.label} {auto} must be above the review threshold {review}: allowed range {allowed}",
                allowed,
            )
        ]
    allowed = f"{review_spec.minimum} to {auto - 1}"
    return [
        FieldError(
            REVIEW_THRESHOLD,
            review_spec.label,
            f"{review_spec.label} {review} must be below the auto-verify threshold {auto}: allowed range {allowed}",
            allowed,
        )
    ]


# --- Resolution ---------------------------------------------------------------------------------


def resolve(values: AuthorityConfigValues) -> EffectiveConfig:
    """Apply the Platform defaults to every value that is not configured (18.6, 9.2)."""
    resolved: dict[str, Any] = {}
    defaulted: list[str] = []
    missing: list[str] = []
    for name, spec in RANGE_FIELDS.items():
        value = getattr(values, name)
        if value is None:
            if spec.mandatory:
                missing.append(name)
            else:
                defaulted.append(name)
                value = Decimal(spec.default) if spec.decimals else spec.default
        resolved[name] = value
    if values.risk_weights is None:
        defaulted.append(RISK_WEIGHTS_FIELD)
        resolved[RISK_WEIGHTS_FIELD] = dict(DEFAULT_RISK_WEIGHTS)
    else:
        resolved[RISK_WEIGHTS_FIELD] = dict(values.risk_weights)
    if values.auto_verification_enabled is None:
        defaulted.append(AUTO_VERIFICATION_FIELD)
        resolved[AUTO_VERIFICATION_FIELD] = DEFAULT_AUTO_VERIFICATION
    else:
        resolved[AUTO_VERIFICATION_FIELD] = values.auto_verification_enabled
    order = list(AuthorityConfigValues.model_fields)
    return EffectiveConfig(
        **resolved,
        defaulted=tuple(sorted(defaulted, key=order.index)),
        missing=tuple(missing),
    )


def changed_values(previous: AuthorityConfigValues, new: AuthorityConfigValues) -> tuple[dict[str, Any], dict[str, Any]]:
    """The previous and new value of each value that differs, for the Audit_Log (18.4)."""
    before = previous.model_dump(mode="json")
    after = new.model_dump(mode="json")
    names = [name for name in AuthorityConfigValues.model_fields if before[name] != after[name]]
    return {n: before[n] for n in names}, {n: after[n] for n in names}
