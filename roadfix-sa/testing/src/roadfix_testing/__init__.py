"""Shared pytest support for RoadFix SA services.

The root ``conftest.py`` loads :mod:`roadfix_testing.postgis` as a pytest plugin, so every
service's tests can request its PostgreSQL 16 + PostGIS 3 fixtures without importing them.
"""

from roadfix_testing.postgis import rollback_connection, rollback_savepoint, rollback_session

__all__ = ["rollback_connection", "rollback_savepoint", "rollback_session"]
