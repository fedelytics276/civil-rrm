"""Unit tests of the Risk_Score formula and Road_Segment property parsing (Requirements 9.1-9.3, 9.7)."""

from __future__ import annotations

import pytest
from roadfix_common.config import DEFAULT_RISK_WEIGHTS, RiskFactor
from roadfix_common.domain import Severity
from roadfix_risk import RiskInputs, calculate_risk_score, parse_road_class, road_inputs

FULL = RiskInputs(
    severity=Severity.CRITICAL,
    traffic_volume_aadt=50_000,
    road_class=1,
    speed_limit_kmh=120,
    near_school=True,
    near_clinic=True,
    near_freight_route=True,
    damage_reports=7,
)
NOTHING_NEARBY = RiskInputs(
    severity=Severity.LOW,
    traffic_volume_aadt=0,
    road_class=5,
    speed_limit_kmh=1,
    near_school=False,
    near_clinic=False,
    near_freight_route=False,
)
OPTIONAL = (
    RiskFactor.TRAFFIC_VOLUME,
    RiskFactor.ROAD_CLASS,
    RiskFactor.SPEED_LIMIT,
    RiskFactor.PROXIMITY_SCHOOLS,
    RiskFactor.PROXIMITY_CLINICS,
    RiskFactor.PROXIMITY_FREIGHT_ROUTES,
)


def test_every_factor_at_maximum_scores_100():
    result = calculate_risk_score(FULL, DEFAULT_RISK_WEIGHTS)
    assert (result.score, result.partial, result.missing_factors) == (100, False, ())


def test_weighted_mean_with_platform_defaults():
    # Severity 40 * 3/4 + traffic 15 * 1/2 + class R2 10 * 4/5 + speed 10 * 60/120 + school 8
    # + damage 5 * 1/3 = 60.17 of 100 weight points.
    inputs = RiskInputs(
        severity=Severity.HIGH,
        traffic_volume_aadt=10_000,
        road_class=2,
        speed_limit_kmh=60,
        near_school=True,
        near_clinic=False,
        near_freight_route=False,
        damage_reports=1,
    )
    assert calculate_risk_score(inputs, DEFAULT_RISK_WEIGHTS).score == 60


def test_rounds_half_up():
    weights = {RiskFactor.SEVERITY: 1, RiskFactor.PROXIMITY_SCHOOLS: 1}
    # (1 * 1/4 + 0) / 2 = 12.5 points
    assert calculate_risk_score(NOTHING_NEARBY, weights).score == 13


def test_unavailable_inputs_contribute_zero_and_mark_partial():
    sparse = RiskInputs(severity=Severity.CRITICAL)
    result = calculate_risk_score(sparse, DEFAULT_RISK_WEIGHTS)
    assert result.missing_factors == OPTIONAL
    assert result.partial
    # Only Severity (40) and the damage count (0 Reports) are known: 40 of 100 points.
    assert result.score == 40
    assert result.score <= calculate_risk_score(FULL, DEFAULT_RISK_WEIGHTS).score


def test_absent_facility_is_not_missing():
    result = calculate_risk_score(NOTHING_NEARBY, DEFAULT_RISK_WEIGHTS)
    assert not result.partial
    assert 0 <= result.score <= 100


@pytest.mark.parametrize("inputs", [FULL, NOTHING_NEARBY, RiskInputs(severity=Severity.LOW)])
def test_higher_severity_never_lowers_the_score(inputs: RiskInputs):
    scores = [
        calculate_risk_score(
            RiskInputs(**{**inputs.__dict__, "severity": severity}), DEFAULT_RISK_WEIGHTS
        ).score
        for severity in Severity
    ]
    assert scores == sorted(scores)


def test_only_severity_weighted():
    weights = {f: 0 for f in RiskFactor} | {RiskFactor.SEVERITY: 100}
    assert [calculate_risk_score(RiskInputs(severity=s), weights).score for s in Severity] == [25, 50, 75, 100]


def test_all_zero_weights_score_zero_and_negative_weight_refused():
    assert calculate_risk_score(FULL, {f: 0 for f in RiskFactor}).score == 0
    with pytest.raises(ValueError):
        calculate_risk_score(FULL, {RiskFactor.SEVERITY: -1})


def test_invalid_inputs_refused():
    with pytest.raises(ValueError):
        RiskInputs(severity=Severity.LOW, road_class=6)
    with pytest.raises(ValueError):
        RiskInputs(severity=Severity.LOW, damage_reports=-1)
    with pytest.raises(ValueError):
        RiskInputs(severity="Severe")


@pytest.mark.parametrize(
    ("value", "expected"),
    [(1, 1), ("2", 2), ("R3", 3), ("u4", 4), (5.0, 5), (0, None), (6, None), ("R6", None), (2.5, None),
     ("arterial", None), ("inf", None), (float("nan"), None), (True, None), (None, None)],
)
def test_parse_road_class(value, expected):
    assert parse_road_class(value) == expected


def test_road_inputs_from_segment_properties():
    assert road_inputs({"traffic_volume_aadt": "12000", "road_class": "R1", "speed_limit_kmh": 80, "name": "M1"}) == (
        12_000,
        1,
        80,
    )
    assert road_inputs({"traffic_volume_aadt": -5, "speed_limit_kmh": 0}) == (None, None, None)
    assert road_inputs(None) == (None, None, None)
