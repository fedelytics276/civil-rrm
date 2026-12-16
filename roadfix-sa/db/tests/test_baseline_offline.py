"""Offline checks of the baseline migration: renders the DDL with ``upgrade --sql`` (no database)."""

from __future__ import annotations

import io
import re

import pytest
from alembic import command
from alembic.script import ScriptDirectory

from roadfix_common.domain.enums import (
    INCIDENT_REJECTION_REASONS,
    AuthorityType,
    GeographicLevel,
    IncidentStatus,
    MunicipalityType,
    ReportChannel,
    Role,
    SettlementArea,
    Severity,
)
from roadfix_db import alembic_config

BASELINE_TABLES = {
    "geographic_unit",
    "geographic_closure",
    "authority",
    "authority_config",
    "road_segment",
    "app_user",
    "user_role_binding",
    "contractor",
    "contractor_accreditation",
    "incident",
    "report",
    "audit_log",
}
LATER_TABLES = {
    "authority_config_version",  # 0003: per-Authority configuration history
    "triage_queue_item",  # 0004: War_Room triage queue
    "report_photo",  # 0005: in-app Report photos
    "report_intake",  # 0005: durable Report intake queue
    "report_intake_day",  # 0005: Reports received per SAST day
    "incident_assignment",  # 0007: Incident assignment history (Routing_Engine)
    "ownership_dispute",  # 0008: ownership disputes
    "ownership_dispute_notification",  # 0008: dispute notification outbox
    "incident_acknowledgement",  # 0009: acknowledgements of assignments
    "incident_escalation",  # 0009: acknowledgement escalation tiers
    "escalation_notification",  # 0009: escalation notification outbox
    "proximity_dataset",  # 0010: school, clinic and freight route datasets (Risk_Engine)
    "proximity_feature",  # 0010: proximity features
    "work_package",  # 0011: work packages of open Incidents
    "work_package_incident",  # 0011: work package members
    "work_order",  # 0012: Work_Orders
    "work_order_line",  # 0012: Incidents on a Work_Order
    "repair_record",  # 0013: Field_App repair records per Work_Order Incident
    "repair_evidence_photo",  # 0013: before and after Repair_Evidence photos
    "planned_closure",  # 0013: planned lane or road closures on Work_Orders
    "qa_work_order",  # 0014: closed Work_Orders processed by the QA_Service
    "inspection",  # 0014: independent inspections of repairs
    "inspection_failure_photo",  # 0014: photos of failed inspections
    "warranty",  # 0014: Warranty_Periods of repairs
    "rework_assignment",  # 0014: rework by the original Contractor at R0
    "repair_audit_selection",  # 0014: drone repair audit decisions at 6 and 12 months
    "budget_allocation",  # 0015: Budget_Allocation per Authority and financial year
    "budget_allocation_unit",  # 0015: Budget_Allocation split across Geographic_Units
    "finance_work_order",  # 0015: closed Work_Orders whose Spend was recorded
    "spend_line",  # 0015: Spend per Incident on a closed Work_Order
    "finance_alert",  # 0015: one-time 90% and "no budget recorded" alerts
    "finance_notification",  # 0015: finance alert notification outbox
    "incident_status_history",  # 0016: Incident status and Severity from each change on
    "campaign",  # 0016: Campaigns
    "campaign_scope",  # 0016: Geographic_Units of a Campaign scope
    "campaign_target",  # 0016: Campaign targets per Geographic_Unit
    "campaign_participant",  # 0016: Authorities that confirmed participation
    "campaign_notification",  # 0016: Campaign creation notice outbox
    "campaign_incident",  # 0016: Campaign Incidents frozen at close
    "dashboard_campaign_state",  # 0017: build status and last-updated time of the Campaign read tables
    "dashboard_incident_fact",  # 0017: per-Incident facts, partitioned by Campaign
    "dashboard_aggregate",  # 0017: additive Campaign_Metrics per Campaign, Settlement_Area and metric
    "dashboard_unlocated_aggregate",  # 0017: the unlocated bucket outside the provincial tree
    "dashboard_filtered_aggregate",  # 0017: counts by Severity, status, source type and day
    "dashboard_budget_fact",  # 0017: Budget_Allocation splits in Campaign scope
    "dashboard_pending_incident",  # 0017: Incidents whose facts may be stale
    "dashboard_reconciliation_alert",  # 0017: reconciliation mismatch alerts
    "dashboard_road_length",  # 0018: paved road length per Settlement_Area
}


def _render(revision_range: str) -> str:
    config = alembic_config()
    config.attributes["configure_logging"] = False
    buffer = io.StringIO()
    config.output_buffer = buffer
    if revision_range.endswith(":base"):
        command.downgrade(config, revision_range, sql=True)
    else:
        command.upgrade(config, revision_range, sql=True)
    return buffer.getvalue()


@pytest.fixture(scope="module")
def upgrade_sql() -> str:
    return _render("head")


def _check_values(sql: str, constraint: str) -> list[str]:
    match = re.search(rf"CONSTRAINT {constraint} CHECK \(\w+ IN \(([^)]*)\)\)", sql)
    assert match, f"{constraint} not found"
    return re.findall(r"'([^']*)'", match.group(1))


def test_single_linear_history_with_baseline_root() -> None:
    script = ScriptDirectory.from_config(alembic_config())
    assert script.get_heads() == [script.get_current_head()]
    assert script.get_base() == "0001"


def test_upgrade_renders_every_baseline_table_and_postgis(upgrade_sql: str) -> None:
    created = set(re.findall(r"^CREATE TABLE (\w+) \(", upgrade_sql, flags=re.MULTILINE))
    assert created == BASELINE_TABLES | LATER_TABLES | {"alembic_version"}
    assert "CREATE EXTENSION IF NOT EXISTS postgis" in upgrade_sql
    # Test-only tables registered on Base.metadata by other test modules never leak in.
    assert "test_owner" not in upgrade_sql and "test_spot" not in upgrade_sql


@pytest.mark.parametrize(
    ("table", "expression"),
    [
        ("geographic_unit", "boundary"),
        ("geographic_unit", "urban_boundary"),
        ("road_segment", "geometry"),
        ("road_segment", "(geometry::geography)"),
        ("incident", "location"),
        ("incident", "(location::geography)"),
        ("report", "location"),
    ],
)
def test_spatial_columns_have_gist_indexes(upgrade_sql: str, table: str, expression: str) -> None:
    assert re.search(rf"CREATE INDEX \w+ ON {table} USING gist \({re.escape(expression)}\)", upgrade_sql)


def test_geometry_columns_are_wgs84(upgrade_sql: str) -> None:
    geometry_types = re.findall(r"geometry\((\w+),(\d+)\)", upgrade_sql)
    assert geometry_types, "no geometry columns rendered"
    assert {srid for _, srid in geometry_types} == {"4326"}


def test_road_segment_has_exactly_one_required_owner(upgrade_sql: str) -> None:
    table = re.search(r"CREATE TABLE road_segment \((.*?)\n\);", upgrade_sql, flags=re.DOTALL)
    assert table
    body = table.group(1)
    assert "owner_authority_id TEXT NOT NULL" in body
    assert re.findall(r"REFERENCES authority \(id\)", body) == ["REFERENCES authority (id)"]
    assert "ON DELETE RESTRICT" in body


def test_one_municipality_type_per_municipality(upgrade_sql: str) -> None:
    assert (
        "CONSTRAINT ck_geographic_unit_one_municipality_type "
        "CHECK ((level = 'Municipality') = (municipality_type IS NOT NULL))"
    ) in upgrade_sql
    assert "FOREIGN KEY(district_id, parent_id, district_type)" in upgrade_sql


@pytest.mark.parametrize(
    ("constraint", "values"),
    [
        ("ck_geographic_unit_level", [v.value for v in GeographicLevel]),
        ("ck_geographic_unit_municipality_type", [v.value for v in MunicipalityType]),
        ("ck_geographic_unit_settlement_area", [v.value for v in SettlementArea]),
        ("ck_authority_authority_type", [v.value for v in AuthorityType]),
        ("ck_user_role_binding_role", [v.value for v in Role]),
        ("ck_incident_status", [v.value for v in IncidentStatus]),
        ("ck_incident_severity", [v.value for v in Severity]),
        ("ck_report_channel", [v.value for v in ReportChannel]),
    ],
)
def test_enum_checks_use_shared_domain_values(upgrade_sql: str, constraint: str, values: list[str]) -> None:
    assert _check_values(upgrade_sql, constraint) == values


def test_incident_rejection_reasons_exclude_other_road_defect(upgrade_sql: str) -> None:
    assert set(_check_values(upgrade_sql, "ck_incident_rejection_reason")) == {
        r.value for r in INCIDENT_REJECTION_REASONS
    }


def test_downgrade_renders_drop_of_every_baseline_table() -> None:
    sql = _render("head:base")
    dropped = set(re.findall(r"^DROP TABLE (\w+);", sql, flags=re.MULTILINE))
    assert dropped == BASELINE_TABLES | LATER_TABLES
