"""The per-Authority configuration values, their allowed ranges and Platform defaults.

Ranges and defaults come from the requirements:

=============================== ================= ===================== ===============
Field                           Allowed range     Platform default      Requirement
=============================== ================= ===================== ===============
acknowledgement SLA             1 to 720 hours    none (mandatory)      18.3, 18.7
Low repair SLA                  1 to 8,760 hours  none (mandatory)      18.3, 18.7
Medium repair SLA               1 to 8,760 hours  720 hours             18.3, 18.6
High repair SLA                 1 to 8,760 hours  168 hours             18.3, 18.6
Critical repair SLA             1 to 8,760 hours  72 hours              18.3, 18.6
merge distance                  1 to 100 m        15 m                  18.3, 18.6
inspection sample rate          0% to 100%        10%                   18.3, 18.6
Warranty_Period                 1 to 60 months    12 months             18.3, 18.6
Risk_Score factor weights       0 to 100 each     DEFAULT_RISK_WEIGHTS  18.3, 9.2, 9.9
proximity distance              50 to 5,000 m     500 m                 9.1, 9.9
Signal_Source rate limit        1 to 10,000 /s    100 /s                20.5, 20.14
review threshold                1 to 99           50                    24.6, 24.15
auto-verify threshold           review+1 to 100   90                    24.10, 24.15
auto-verification               on / off          off                   24.10, 24.16
waiting period                  1 to 60 days      7 days                23.3, 24.15
expiry period                   1 to 365 days     30 days               24.14, 24.15
detection gap fraction          1% to 100%        50%                   27.9, 27.13
Raw_Imagery retention period    1 to 90 days      30 days               28.2, 28.10
=============================== ================= ===================== ===============

The requirements give no default Risk_Score factor weights; :data:`DEFAULT_RISK_WEIGHTS` are
initial values (Severity weighted highest) to be calibrated by the sponsor.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from roadfix_common.domain.enums import Severity


class RiskFactor(StrEnum):
    """Risk_Score factors (Requirement 9.1), each with a configurable weight."""

    SEVERITY = "severity"
    TRAFFIC_VOLUME = "traffic_volume"
    ROAD_CLASS = "road_class"
    SPEED_LIMIT = "speed_limit"
    PROXIMITY_SCHOOLS = "proximity_schools"
    PROXIMITY_CLINICS = "proximity_clinics"
    PROXIMITY_FREIGHT_ROUTES = "proximity_freight_routes"
    DAMAGE_REPORTS = "damage_reports"


DEFAULT_RISK_WEIGHTS: Mapping[RiskFactor, int] = MappingProxyType(
    {
        RiskFactor.SEVERITY: 40,
        RiskFactor.TRAFFIC_VOLUME: 15,
        RiskFactor.ROAD_CLASS: 10,
        RiskFactor.SPEED_LIMIT: 10,
        RiskFactor.PROXIMITY_SCHOOLS: 8,
        RiskFactor.PROXIMITY_CLINICS: 7,
        RiskFactor.PROXIMITY_FREIGHT_ROUTES: 5,
        RiskFactor.DAMAGE_REPORTS: 5,
    }
)
RISK_WEIGHT_MIN = 0
RISK_WEIGHT_MAX = 100
RISK_WEIGHTS_FIELD = "risk_weights"
RISK_WEIGHTS_LABEL = "Risk_Score factor weight"
AUTO_VERIFICATION_FIELD = "auto_verification_enabled"
DEFAULT_AUTO_VERIFICATION = False


def repair_sla_field(severity: Severity) -> str:
    """Name of the repair SLA field for ``severity``, e.g. ``repair_sla_low_hours``."""
    return f"repair_sla_{Severity(severity).value.lower()}_hours"


@dataclass(frozen=True)
class RangeField:
    """A numeric configuration value with an inclusive allowed range."""

    name: str
    label: str
    minimum: int
    maximum: int
    unit: str
    default: int | None
    """Platform default; ``None`` when the value is mandatory and has no default."""
    decimals: int = 0
    """Decimal places allowed; 0 means a whole number."""
    sla: bool = False
    """Whether changing the value needs the ``sla:manage`` permission."""

    def allowed_range(self, minimum: int | None = None) -> str:
        low = self.minimum if minimum is None else minimum
        if self.unit == "%":
            return f"{low:,}% to {self.maximum:,}%"
        unit = f" {self.unit}" if self.unit else ""
        return f"{low:,} to {self.maximum:,}{unit}"

    @property
    def mandatory(self) -> bool:
        return self.default is None


ACKNOWLEDGEMENT_SLA = "acknowledgement_sla_hours"
REVIEW_THRESHOLD = "review_threshold"
AUTO_VERIFY_THRESHOLD = "auto_verify_threshold"

_REPAIR_SLA_DEFAULTS = {Severity.LOW: None, Severity.MEDIUM: 720, Severity.HIGH: 168, Severity.CRITICAL: 72}

_FIELDS: tuple[RangeField, ...] = (
    RangeField(ACKNOWLEDGEMENT_SLA, "acknowledgement SLA", 1, 720, "hours", None, sla=True),
    *(
        RangeField(repair_sla_field(s), f"{s.value} repair SLA", 1, 8_760, "hours", _REPAIR_SLA_DEFAULTS[s], sla=True)
        for s in Severity
    ),
    RangeField("merge_distance_m", "merge distance", 1, 100, "m", 15, decimals=2),
    RangeField("inspection_sample_rate_pct", "inspection sample rate", 0, 100, "%", 10, decimals=2),
    RangeField("warranty_period_months", "Warranty_Period", 1, 60, "months", 12),
    RangeField("proximity_distance_m", "proximity distance", 50, 5_000, "m", 500),
    RangeField(
        "signal_source_rate_limit_per_s", "Signal_Source rate limit", 1, 10_000, "payloads per second", 100
    ),
    RangeField(REVIEW_THRESHOLD, "review threshold", 1, 99, "", 50),
    RangeField(AUTO_VERIFY_THRESHOLD, "auto-verify threshold", 2, 100, "", 90),
    RangeField("waiting_period_days", "waiting period", 1, 60, "days", 7),
    RangeField("expiry_period_days", "expiry period", 1, 365, "days", 30),
    RangeField("detection_gap_fraction_pct", "detection gap fraction", 1, 100, "%", 50, decimals=2),
    RangeField("raw_imagery_retention_days", "Raw_Imagery retention period", 1, 90, "days", 30),
)

RANGE_FIELDS: Mapping[str, RangeField] = MappingProxyType({f.name: f for f in _FIELDS})
"""Every numeric configuration value, by name."""

SLA_FIELDS: frozenset[str] = frozenset(f.name for f in _FIELDS if f.sla)
"""Values whose change needs ``sla:manage`` and must leave both mandatory SLAs set (8.8)."""

ROUTING_REQUIRED_FIELDS: tuple[str, ...] = (ACKNOWLEDGEMENT_SLA, repair_sla_field(Severity.LOW))
"""Values without a Platform default; while either is missing routing is blocked (18.7)."""

CONFIG_FIELDS: frozenset[str] = frozenset({*RANGE_FIELDS, RISK_WEIGHTS_FIELD, AUTO_VERIFICATION_FIELD})
"""Every configuration value name a change may contain."""


def label_of(field: str) -> str:
    if field in RANGE_FIELDS:
        return RANGE_FIELDS[field].label
    if field == RISK_WEIGHTS_FIELD or field.startswith(f"{RISK_WEIGHTS_FIELD}."):
        return RISK_WEIGHTS_LABEL
    if field == AUTO_VERIFICATION_FIELD:
        return "auto-verification"
    return field
