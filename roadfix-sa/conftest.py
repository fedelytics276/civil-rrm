"""Shared pytest configuration for every Python service in the RoadFix SA monorepo.

- Registers the Hypothesis ``ci`` profile (``max_examples=100``) and loads it by default.
  Set ``HYPOTHESIS_PROFILE`` to load another registered profile.
- Registers the ``property(number)`` marker that tags each property-based test with the
  number of the design-document correctness property it implements, and rejects
  malformed uses at collection time.
- Loads the ``roadfix_testing.postgis`` plugin: disposable PostgreSQL 16 + PostGIS 3 fixtures
  (``postgis_engine``, ``db_connection``, ``db_session``; see that module).
"""

from __future__ import annotations

import os

import pytest
from hypothesis import settings

pytest_plugins = ["roadfix_testing.postgis"]

HYPOTHESIS_CI_PROFILE = "ci"
PROPERTY_MARKER = "property"

settings.register_profile(
    HYPOTHESIS_CI_PROFILE,
    max_examples=100,
    # PostGIS-backed properties run against a Testcontainers database whose latency
    # varies between runs; a per-example deadline would make them flaky.
    deadline=None,
    # Print the reproduction blob for any failure so CI failures can be replayed locally.
    print_blob=True,
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", HYPOTHESIS_CI_PROFILE))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{PROPERTY_MARKER}(number): property-based test implementing design-document "
        "correctness property <number> (Feature: national-pothole-management).",
    )


def _property_marker_error(mark: pytest.Mark) -> str | None:
    if mark.kwargs or len(mark.args) != 1:
        return "takes exactly one positional argument, the property number"
    number = mark.args[0]
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        return f"property number must be a positive integer, got {number!r}"
    return None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    errors = [
        f"{item.nodeid}: @pytest.mark.{PROPERTY_MARKER} {error}"
        for item in items
        for mark in item.iter_markers(name=PROPERTY_MARKER)
        if (error := _property_marker_error(mark)) is not None
    ]
    if errors:
        raise pytest.UsageError("\n".join(errors))
