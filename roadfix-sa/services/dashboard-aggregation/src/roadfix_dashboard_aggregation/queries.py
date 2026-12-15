"""SQL of the dashboard aggregation worker: where the read tables come from.

**Incident facts.** :data:`FACT_SOURCE` yields one row per Campaign and Campaign Incident, in the
columns of ``dashboard_incident_fact`` (:data:`FACT_COLUMNS`), from three branches:

* *active, located*: the Campaign Incident rule of Requirement 2.7, through
  ``roadfix_campaigns.inclusion.INCLUSION_EXPRESSION`` / ``INCLUSION_CONDITION``, with the live
  Incident state;
* *closed, located*: ``campaign_incident``, the Campaign Incidents frozen at close with their
  status, Severity and Geographic_Units as they stood at 23:59:59 SAST on the end date (2.8);
* *unlocated*: Incidents flagged "unlocated" (1.5) that meet the time part of the rule
  (reported before the end, and reported from the start or open at the start). Their scope
  cannot be evaluated, so they form the separate unlocated bucket of every Campaign and never
  enter the provincial tree (1.6, 3.9). Only Campaigns whose status is in
  ``:unlocated_statuses`` get this branch.

Every time-dependent value is taken as of the end of the Campaign period (``c.ends_at``):
verification, the SLA_Breach mark, the latest change to ``repaired`` (from
``incident_status_history``) and Spend from Work_Orders closed from the start to the end of the
Campaign. For an active Campaign this is the current state. The first detection source is
``report`` for every Incident until Signals are linked to Incidents (Fusion_Engine, 24).

Parameters: ``:campaign_id`` (NULL: every Campaign), ``:incident_ids`` (NULL: every Incident)
and ``:unlocated_statuses``.

**Budget facts.** :data:`BUDGET_SOURCE` yields the Budget_Allocation split amounts of every
Authority recorded against a unit in the scope of Campaign ``:campaign_id`` (the unit or one of
its ancestors is a scope unit), for financial years overlapping the Campaign dates.

**Expected aggregates.** :func:`leaf_expected`, :data:`UNLOCATED_EXPECTED` and
:func:`filtered_expected` compute the aggregate rows from the stored facts; the worker writes
them and the reconciliation job compares them with what is stored.
"""

from __future__ import annotations

from roadfix_campaigns.inclusion import INCLUSION_CONDITION, INCLUSION_EXPRESSION, STATUS_AT_START, TERMINAL_STATUSES
from roadfix_common.domain import (
    CampaignInclusion,
    CampaignStatus,
    FirstDetectionSource,
    GeographicLevel,
    IncidentStatus,
)

from roadfix_dashboard_aggregation.metrics import FACT_METRICS, FILTERED_COLUMNS, LEAF_METRICS, METRIC_SQL


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


SAST_ZONE = "Africa/Johannesburg"
_ACTIVE = _literal(CampaignStatus.ACTIVE.value)
_CLOSED = _literal(CampaignStatus.CLOSED.value)
_TERMINAL = ", ".join(_literal(s.value) for s in sorted(TERMINAL_STATUSES))
_REPORTED = _literal(CampaignInclusion.REPORTED_DURING_CAMPAIGN.value)
_OPEN_AT_START = _literal(CampaignInclusion.OPEN_AT_START.value)
_REPAIRED = _literal(IncidentStatus.REPAIRED.value)
_REPAIRED_OR_CLOSED = f"{_REPAIRED}, {_literal(IncidentStatus.CLOSED.value)}"
_SOURCE_TYPE = _literal(FirstDetectionSource.REPORT.value)
_SETTLEMENT_AREA = _literal(GeographicLevel.SETTLEMENT_AREA.value)

CAMPAIGN_PARAM = "CAST(:campaign_id AS uuid)"
INCIDENTS_PARAM = "CAST(:incident_ids AS uuid[])"
SAS_PARAM = "CAST(:settlement_area_ids AS text[])"

_FILTER = (
    f"({CAMPAIGN_PARAM} IS NULL OR c.id = {CAMPAIGN_PARAM})"
    f" AND ({INCIDENTS_PARAM} IS NULL OR i.id = ANY({INCIDENTS_PARAM}))"
)

UNLOCATED_CONDITION = f"""(i.is_unlocated AND i.created_at < c.ends_at
        AND (i.created_at >= c.starts_at OR {STATUS_AT_START} NOT IN ({_TERMINAL})))"""
"""Incident ``i`` is unlocated and meets the time part of the rule of 2.7 for Campaign ``c``."""

FACT_BRANCHES = f"""
    SELECT c.id AS campaign_id, i.id AS incident_id, {INCLUSION_EXPRESSION} AS inclusion, i.status, i.severity,
           i.province_id, i.municipality_id, i.settlement_area_id, i.authority_id, i.created_at AS reported_at,
           i.verified_at, i.sla_breach_marked_at, i.sla_breach_repair_due_at, c.starts_at, c.ends_at
    FROM campaign c JOIN incident i ON {INCLUSION_CONDITION}
    WHERE c.status = {_ACTIVE} AND {_FILTER}
    UNION ALL
    SELECT ci.campaign_id, ci.incident_id, ci.inclusion, ci.status, ci.severity, ci.province_id,
           ci.municipality_id, ci.settlement_area_id, ci.authority_id, ci.reported_at, i.verified_at,
           i.sla_breach_marked_at, i.sla_breach_repair_due_at, c.starts_at, c.ends_at
    FROM campaign_incident ci JOIN campaign c ON c.id = ci.campaign_id JOIN incident i ON i.id = ci.incident_id
    WHERE c.status = {_CLOSED} AND {_FILTER}
    UNION ALL
    SELECT c.id, i.id, CASE WHEN i.created_at >= c.starts_at THEN {_REPORTED} ELSE {_OPEN_AT_START} END,
           i.status, i.severity, NULL, NULL, NULL, i.authority_id, i.created_at, i.verified_at,
           i.sla_breach_marked_at, i.sla_breach_repair_due_at, c.starts_at, c.ends_at
    FROM campaign c JOIN incident i ON {UNLOCATED_CONDITION}
    WHERE c.status = ANY(CAST(:unlocated_statuses AS text[])) AND {_FILTER}
"""
"""The (Campaign, Incident) pairs of :data:`FACT_SOURCE`, before the derived columns."""

FACT_COLUMNS: tuple[str, ...] = (
    "campaign_id",
    "incident_id",
    "inclusion",
    "status",
    "severity",
    "province_id",
    "municipality_id",
    "settlement_area_id",
    "authority_id",
    "source_type",
    "reported_at",
    "reported_on",
    "verified_at",
    "repaired_at",
    "sla_breach_marked_at",
    "sla_breach_repair_due_at",
    "repaired_within_sla",
    "spend",
)
"""Columns of ``dashboard_incident_fact`` derived from the operational tables."""

FACT_SOURCE = f"""
    SELECT s.campaign_id, s.incident_id, s.inclusion, s.status, s.severity, s.province_id, s.municipality_id,
           s.settlement_area_id, s.authority_id, {_SOURCE_TYPE} AS source_type, s.reported_at,
           CAST(s.reported_at AT TIME ZONE '{SAST_ZONE}' AS date) AS reported_on,
           CASE WHEN s.verified_at < s.ends_at THEN s.verified_at END AS verified_at,
           r.repaired_at, b.sla_breach_marked_at, b.sla_breach_repair_due_at,
           (s.status IN ({_REPAIRED_OR_CLOSED}) AND b.sla_breach_marked_at IS NULL) AS repaired_within_sla,
           COALESCE(sp.spend, 0) AS spend
    FROM ({FACT_BRANCHES}) s
    CROSS JOIN LATERAL (
        SELECT CASE WHEN s.sla_breach_marked_at < s.ends_at THEN s.sla_breach_marked_at END AS sla_breach_marked_at,
               CASE WHEN s.sla_breach_marked_at < s.ends_at THEN s.sla_breach_repair_due_at END
                   AS sla_breach_repair_due_at
    ) b
    LEFT JOIN LATERAL (
        SELECT max(h.changed_at) AS repaired_at FROM incident_status_history h
        WHERE h.incident_id = s.incident_id AND h.status = {_REPAIRED} AND h.changed_at < s.ends_at
    ) r ON true
    LEFT JOIN LATERAL (
        SELECT sum(sl.repair_cost) AS spend FROM spend_line sl
        WHERE sl.incident_id = s.incident_id AND sl.closed_at >= s.starts_at AND sl.closed_at < s.ends_at
    ) sp ON true
"""
"""Every Campaign Incident fact, in :data:`FACT_COLUMNS` order."""

_FACT_LIST = ", ".join(FACT_COLUMNS)
_UPDATES = ", ".join(f"{c} = EXCLUDED.{c}" for c in (*FACT_COLUMNS[2:], "refreshed_at"))

INSERT_FACTS = f"""
    INSERT INTO dashboard_incident_fact ({_FACT_LIST}, refreshed_at)
    SELECT {_FACT_LIST}, :now FROM ({FACT_SOURCE}) src
    ON CONFLICT (campaign_id, incident_id) DO UPDATE SET {_UPDATES}
"""

AFFECTED_CAMPAIGNS = f"""
    SELECT DISTINCT campaign_id FROM ({FACT_BRANCHES}) s
    UNION
    SELECT DISTINCT campaign_id FROM dashboard_incident_fact WHERE incident_id = ANY({INCIDENTS_PARAM})
"""
"""Campaigns whose facts may change when the Incidents ``:incident_ids`` change."""

STORED_FACTS = f"SELECT {_FACT_LIST} FROM dashboard_incident_fact WHERE campaign_id = {CAMPAIGN_PARAM}"

# --- Budget ---------------------------------------------------------------------------------

BUDGET_COLUMNS = ("campaign_id", "authority_id", "financial_year", "geographic_unit_id", "is_settlement_area", "amount")

BUDGET_SOURCE = f"""
    SELECT c.id AS campaign_id, bu.authority_id, bu.financial_year, bu.geographic_unit_id,
           (gu.level = {_SETTLEMENT_AREA}) AS is_settlement_area, bu.amount
    FROM campaign c
    JOIN budget_allocation ba ON ba.starts_on <= c.end_date AND ba.ends_on >= c.start_date
    JOIN budget_allocation_unit bu ON bu.authority_id = ba.authority_id AND bu.financial_year = ba.financial_year
    JOIN geographic_unit gu ON gu.id = bu.geographic_unit_id
    WHERE c.id = {CAMPAIGN_PARAM}
      AND (CAST(:authority_id AS text) IS NULL OR bu.authority_id = CAST(:authority_id AS text))
      AND EXISTS (
          SELECT 1 FROM campaign_scope cs JOIN geographic_closure gc ON gc.ancestor_id = cs.geographic_unit_id
          WHERE cs.campaign_id = c.id AND gc.descendant_id = bu.geographic_unit_id)
"""

STORED_BUDGET = f"""
    SELECT {", ".join(BUDGET_COLUMNS)} FROM dashboard_budget_fact
    WHERE campaign_id = {CAMPAIGN_PARAM}
      AND (CAST(:authority_id AS text) IS NULL OR authority_id = CAST(:authority_id AS text))
"""

# --- Expected aggregates --------------------------------------------------------------------


def _alias(index: int) -> str:
    return f"m{index}"


def _values(metrics: tuple, source: str) -> str:
    rows = ", ".join(
        f"({_literal(metric.value)}, CAST(COALESCE({source}.{_alias(i)}, 0) AS numeric))" for i, metric in enumerate(metrics)
    )
    return f"CROSS JOIN LATERAL (VALUES {rows}) AS m(metric, value)"


_FACT_AGGREGATES = ", ".join(f"{METRIC_SQL[metric]} AS {_alias(i)}" for i, metric in enumerate(FACT_METRICS))
_BUDGET_ALIAS = _alias(len(FACT_METRICS))
assert LEAF_METRICS == (*FACT_METRICS, LEAF_METRICS[-1])


def leaf_expected() -> str:
    """Leaf rows (settlement_area_id, metric, value) of Campaign ``:campaign_id`` computed from its
    located facts and Settlement_Area budget facts, for ``:settlement_area_ids`` (NULL: all)."""
    fact_columns = ", ".join(f"f.{_alias(i)}" for i in range(len(FACT_METRICS)))
    return f"""
    WITH f AS (
        SELECT f.settlement_area_id, {_FACT_AGGREGATES}
        FROM dashboard_incident_fact f
        WHERE f.campaign_id = {CAMPAIGN_PARAM} AND f.settlement_area_id IS NOT NULL
          AND ({SAS_PARAM} IS NULL OR f.settlement_area_id = ANY({SAS_PARAM}))
        GROUP BY f.settlement_area_id
    ), b AS (
        SELECT geographic_unit_id AS settlement_area_id, sum(amount) AS {_BUDGET_ALIAS}
        FROM dashboard_budget_fact
        WHERE campaign_id = {CAMPAIGN_PARAM} AND is_settlement_area
          AND ({SAS_PARAM} IS NULL OR geographic_unit_id = ANY({SAS_PARAM}))
        GROUP BY geographic_unit_id
    ), leaf AS (
        SELECT settlement_area_id, {fact_columns}, b.{_BUDGET_ALIAS} FROM f FULL JOIN b USING (settlement_area_id)
    )
    SELECT leaf.settlement_area_id, m.metric, m.value FROM leaf {_values(LEAF_METRICS, "leaf")}
    """


UNLOCATED_EXPECTED = f"""
    SELECT m.metric, m.value FROM (
        SELECT {_FACT_AGGREGATES} FROM dashboard_incident_fact f
        WHERE f.campaign_id = {CAMPAIGN_PARAM} AND f.settlement_area_id IS NULL
    ) u {_values(FACT_METRICS, "u")}
"""
"""Unlocated bucket rows (metric, value) of Campaign ``:campaign_id``; always every metric."""

FILTERED_KEY = ("settlement_area_id", "severity", "status", "source_type", "reported_on")
FILTERED_VALUES = tuple(FILTERED_COLUMNS)


def filtered_expected() -> str:
    """Filtered aggregate rows of Campaign ``:campaign_id`` for ``:settlement_area_ids`` (NULL: all)."""
    values = ", ".join(f"{METRIC_SQL[metric]} AS {column}" for column, metric in FILTERED_COLUMNS.items())
    key = ", ".join(f"f.{c}" for c in FILTERED_KEY)
    return f"""
    SELECT {key}, {values}
    FROM dashboard_incident_fact f
    WHERE f.campaign_id = {CAMPAIGN_PARAM} AND f.settlement_area_id IS NOT NULL
      AND ({SAS_PARAM} IS NULL OR f.settlement_area_id = ANY({SAS_PARAM}))
    GROUP BY {key}
    """


__all__ = [
    "AFFECTED_CAMPAIGNS",
    "BUDGET_COLUMNS",
    "BUDGET_SOURCE",
    "FACT_BRANCHES",
    "FACT_COLUMNS",
    "FACT_SOURCE",
    "FILTERED_KEY",
    "FILTERED_VALUES",
    "INSERT_FACTS",
    "STORED_BUDGET",
    "STORED_FACTS",
    "UNLOCATED_CONDITION",
    "UNLOCATED_EXPECTED",
    "filtered_expected",
    "leaf_expected",
]
