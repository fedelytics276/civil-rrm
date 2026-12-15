"""The pure routing decision (Requirements 6.2, 6.3, 6.4) and the rate rounding (6.11)."""

from __future__ import annotations

import pytest

from roadfix_routing import RouteKind, SegmentCandidate, decide_route, rate_pct


def seg(segment_id: str, owner: str, distance_m: float) -> SegmentCandidate:
    return SegmentCandidate(segment_id, owner, distance_m)


def test_no_segment_is_no_road_match():
    assert decide_route([]).kind is RouteKind.NO_ROAD_MATCH


def test_segment_beyond_30_m_is_no_road_match():
    assert decide_route([seg("s1", "JRA", 30.01)]).kind is RouteKind.NO_ROAD_MATCH


def test_nearest_owner_wins_at_exactly_30_m():
    decision = decide_route([seg("s1", "JRA", 30.0)])
    assert (decision.kind, decision.authority_id) == (RouteKind.ASSIGN, "JRA")


def test_unique_nearest_segment_decides():
    decision = decide_route([seg("far", "GT", 12.0), seg("near", "JRA", 4.0)])
    assert (decision.kind, decision.authority_id, decision.match.road_segment_id) == (RouteKind.ASSIGN, "JRA", "near")


@pytest.mark.parametrize("gap", [0.0, 0.5, 1.0])
def test_different_owner_within_1_m_is_ambiguous(gap: float):
    decision = decide_route([seg("a", "JRA", 10.0), seg("b", "GT", 10.0 + gap), seg("c", "SANRAL", 25.0)])
    assert decision.kind is RouteKind.AMBIGUOUS_OWNERSHIP
    assert decision.authority_id is None
    assert [c.road_segment_id for c in decision.tied] == ["a", "b"]


def test_different_owner_beyond_1_m_is_not_ambiguous():
    decision = decide_route([seg("a", "JRA", 10.0), seg("b", "GT", 11.2)])
    assert (decision.kind, decision.authority_id) == (RouteKind.ASSIGN, "JRA")


def test_same_owner_within_1_m_is_not_ambiguous():
    decision = decide_route([seg("b", "JRA", 10.3), seg("a", "JRA", 10.0)])
    assert (decision.kind, decision.match.road_segment_id) == (RouteKind.ASSIGN, "a")


def test_tie_partner_beyond_radius_is_ignored():
    decision = decide_route([seg("a", "JRA", 29.6), seg("b", "GT", 30.4)])
    assert (decision.kind, decision.authority_id) == (RouteKind.ASSIGN, "JRA")


@pytest.mark.parametrize(
    ("numerator", "denominator", "expected"),
    [(1, 3, 33.3), (2, 3, 66.7), (1, 8, 12.5), (1, 16, 6.3), (5, 5, 100.0), (0, 4, 0.0), (0, 0, None)],
)
def test_rate_pct_rounds_half_up_to_one_decimal(numerator: int, denominator: int, expected: float | None):
    assert rate_pct(numerator, denominator) == expected
