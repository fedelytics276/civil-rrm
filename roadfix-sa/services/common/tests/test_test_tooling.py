"""Checks that the shared pytest/Hypothesis setup in the root conftest.py is active."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import settings

ROOT_CONFTEST = Path(__file__).resolve().parents[3] / "conftest.py"


def test_hypothesis_ci_profile_runs_100_examples() -> None:
    assert settings.get_profile("ci").max_examples == 100
    assert settings.default.max_examples == 100


def test_property_marker_is_registered(pytestconfig: pytest.Config) -> None:
    markers = pytestconfig.getini("markers")
    assert any(line.startswith("property(number):") for line in markers)


def test_property_marker_with_number_is_collected_and_runs(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(ROOT_CONFTEST.read_text())
    pytester.makepyfile(
        """
        import pytest
        from hypothesis import given, strategies as st

        @pytest.mark.property(2)
        @given(st.integers())
        def test_tagged(x):
            assert x == x
        """
    )
    result = pytester.runpytest("--strict-markers", "-m", "property")
    result.assert_outcomes(passed=1)


@pytest.mark.parametrize("bad_args", ["", '"two"', "0", "True", "2, 3"])
def test_property_marker_without_valid_number_is_rejected(
    pytester: pytest.Pytester, bad_args: str
) -> None:
    pytester.makeconftest(ROOT_CONFTEST.read_text())
    pytester.makepyfile(
        f"""
        import pytest

        @pytest.mark.property({bad_args})
        def test_tagged():
            pass
        """
    )
    result = pytester.runpytest("--strict-markers")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*@pytest.mark.property*"])
