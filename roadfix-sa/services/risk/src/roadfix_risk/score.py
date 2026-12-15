"""The Risk_Score formula (Requirements 9.1-9.3, 9.7). Pure: no database, no clock.

Each factor gets a level from 0 to 1:

==========================  ===========================================================
Factor                      Level
==========================  ===========================================================
severity                    Low 1/4, Medium 2/4, High 3/4, Critical 1
traffic_volume              AADT / 20,000 vehicles per day, capped at 1
road_class                  functional class 1 (principal arterial) 1, 2 4/5, ... 5 1/5
speed_limit                 speed limit / 120 km/h, capped at 1
proximity_schools           1 if a school lies within the proximity distance, else 0
proximity_clinics           1 if a clinic lies within the proximity distance, else 0
proximity_freight_routes    1 if a freight route lies within the proximity distance, else 0
damage_reports              linked damage/accident Reports / 3, capped at 1
==========================  ===========================================================

``Risk_Score = round_half_up(100 * sum(weight * level) / sum(weight))``, computed with exact
fractions. Every level is in [0, 1] and every weight is 0 to 100 with at least one above 0
(validated by the configuration, 18.3), so the score is an integer from 0 to 100. The
Severity level rises with Severity and its weight is not negative, so with the other inputs
fixed a higher Severity never lowers the score (9.3, design Property 19).

A factor whose input is unavailable (9.7) contributes 0 but keeps its weight in the
denominator, so missing data never raises a score; it is listed in ``missing_factors`` and the
score is "partial". The caps and scales are initial values to be calibrated by the sponsor.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from math import floor, isfinite
from typing import Any

from roadfix_common.config import RiskFactor
from roadfix_common.domain import Severity

MIN_SCORE = 0
MAX_SCORE = 100

SEVERITY_LEVELS: Mapping[Severity, Fraction] = {
    Severity.LOW: Fraction(1, 4),
    Severity.MEDIUM: Fraction(2, 4),
    Severity.HIGH: Fraction(3, 4),
    Severity.CRITICAL: Fraction(1),
}
FULL_TRAFFIC_AADT = 20_000
"""Annual average daily traffic at or above which the traffic factor is at its maximum."""
ROAD_CLASSES = 5
"""Functional road classes 1 (principal arterial) to 5 (local), as in RISFSA R1-R5 / U1-U5."""
FULL_SPEED_KMH = 120
"""Speed limit at or above which the speed factor is at its maximum (the national limit)."""
FULL_DAMAGE_REPORTS = 3
"""Linked damage/accident Reports at or above which the damage factor is at its maximum."""

TRAFFIC_VOLUME_PROPERTY = "traffic_volume_aadt"
ROAD_CLASS_PROPERTY = "road_class"
SPEED_LIMIT_PROPERTY = "speed_limit_kmh"
"""Road_Segment ``properties`` keys the road factors are read from (GeoJSON import, 7.7)."""

MAX_SPEED_LIMIT_KMH = 200
MAX_TRAFFIC_AADT = 1_000_000


@dataclass(frozen=True)
class RiskInputs:
    """The factor inputs of one Incident; ``None`` means the input is unavailable (9.7)."""

    severity: Severity
    traffic_volume_aadt: int | None = None
    road_class: int | None = None
    """Functional class 1 to 5."""
    speed_limit_kmh: int | None = None
    near_school: bool | None = None
    near_clinic: bool | None = None
    near_freight_route: bool | None = None
    damage_reports: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "severity", Severity(self.severity))
        if self.road_class is not None and not 1 <= self.road_class <= ROAD_CLASSES:
            raise ValueError(f"road_class must be 1 to {ROAD_CLASSES}")
        for name in ("traffic_volume_aadt", "speed_limit_kmh", "damage_reports"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} must not be negative")

    def to_json(self) -> dict[str, Any]:
        return {
            "severity": self.severity.value,
            "traffic_volume_aadt": self.traffic_volume_aadt,
            "road_class": self.road_class,
            "speed_limit_kmh": self.speed_limit_kmh,
            "near_school": self.near_school,
            "near_clinic": self.near_clinic,
            "near_freight_route": self.near_freight_route,
            "damage_reports": self.damage_reports,
        }


@dataclass(frozen=True)
class RiskScore:
    """A calculated Risk_Score and the factors that were unavailable."""

    score: int
    missing_factors: tuple[RiskFactor, ...] = ()
    levels: Mapping[RiskFactor, Fraction] = field(default_factory=dict)

    @property
    def partial(self) -> bool:
        return bool(self.missing_factors)


def _ratio(value: int, full: int) -> Fraction:
    return min(Fraction(value, full), Fraction(1))


def _presence(value: bool | None) -> Fraction | None:
    return None if value is None else Fraction(int(value))


def factor_levels(inputs: RiskInputs) -> dict[RiskFactor, Fraction | None]:
    """The level (0 to 1) of every factor, ``None`` for an unavailable input."""
    return {
        RiskFactor.SEVERITY: SEVERITY_LEVELS[inputs.severity],
        RiskFactor.TRAFFIC_VOLUME: (
            None if inputs.traffic_volume_aadt is None else _ratio(inputs.traffic_volume_aadt, FULL_TRAFFIC_AADT)
        ),
        RiskFactor.ROAD_CLASS: (
            None if inputs.road_class is None else Fraction(ROAD_CLASSES + 1 - inputs.road_class, ROAD_CLASSES)
        ),
        RiskFactor.SPEED_LIMIT: (
            None if inputs.speed_limit_kmh is None else _ratio(inputs.speed_limit_kmh, FULL_SPEED_KMH)
        ),
        RiskFactor.PROXIMITY_SCHOOLS: _presence(inputs.near_school),
        RiskFactor.PROXIMITY_CLINICS: _presence(inputs.near_clinic),
        RiskFactor.PROXIMITY_FREIGHT_ROUTES: _presence(inputs.near_freight_route),
        RiskFactor.DAMAGE_REPORTS: _ratio(inputs.damage_reports, FULL_DAMAGE_REPORTS),
    }


def calculate_risk_score(inputs: RiskInputs, weights: Mapping[RiskFactor, int]) -> RiskScore:
    """The Risk_Score of ``inputs`` with factor ``weights`` (each 0 to 100; a factor with no
    weight counts as 0)."""
    levels = factor_levels(inputs)
    total_weight = 0
    weighted = Fraction(0)
    resolved: dict[RiskFactor, Fraction] = {}
    for factor in RiskFactor:
        weight = int(weights.get(factor, 0))
        if weight < 0:
            raise ValueError(f"weight of {factor.value} must not be negative")
        level = levels[factor]
        resolved[factor] = Fraction(0) if level is None else level
        total_weight += weight
        weighted += weight * resolved[factor]
    score = 0 if total_weight == 0 else floor(MAX_SCORE * weighted / total_weight + Fraction(1, 2))
    missing = tuple(f for f in RiskFactor if levels[f] is None)
    return RiskScore(score=max(MIN_SCORE, min(MAX_SCORE, score)), missing_factors=missing, levels=resolved)


# --- Road_Segment properties -------------------------------------------------------------------


def _whole_number(value: Any, low: int, high: int) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, int | float) or not isfinite(value):
        return None
    number = round(value)
    return number if low <= number <= high else None


def parse_road_class(value: Any) -> int | None:
    """Functional class 1-5 from ``1``, ``"2"``, ``"R3"`` or ``"U4"``; ``None`` if not recognised."""
    if isinstance(value, str):
        text = value.strip().upper()
        if len(text) == 2 and text[0] in "RU":
            text = text[1]
        value = text
    number = _whole_number(value, 1, ROAD_CLASSES)
    return number if number is not None and float(value) == number else None


def road_inputs(properties: Mapping[str, Any] | None) -> tuple[int | None, int | None, int | None]:
    """Traffic volume (AADT), road class and speed limit from Road_Segment ``properties``.

    ``None`` (no matched Road_Segment) or a missing or invalid value makes that input
    unavailable.
    """
    if not properties:
        return None, None, None
    return (
        _whole_number(properties.get(TRAFFIC_VOLUME_PROPERTY), 0, MAX_TRAFFIC_AADT),
        parse_road_class(properties.get(ROAD_CLASS_PROPERTY)),
        _whole_number(properties.get(SPEED_LIMIT_PROPERTY), 1, MAX_SPEED_LIMIT_KMH),
    )
