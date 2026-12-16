"""The dashboard aggregation worker (design: CQRS for dashboards, Roll-up aggregation model).

:class:`DashboardAggregationService` keeps the read tables of revision ``0017`` in step with the
operational tables. :mod:`roadfix_dashboard_aggregation.consumer` and
:mod:`roadfix_dashboard_aggregation.tasks` only call it. "Now" comes from the Audit_Log clock.

**What is held (1.6, 3.9).** Per Campaign: one fact per Campaign Incident
(``dashboard_incident_fact``, see :mod:`~roadfix_dashboard_aggregation.queries`), the additive
Campaign_Metrics per Settlement_Area (``dashboard_aggregate``), the same counts split by
Severity, status, first detection source and reported day (``dashboard_filtered_aggregate``)
and the unlocated bucket (``dashboard_unlocated_aggregate``). Leaf values exist only at
Settlement_Area level and are always recomputed from the facts of that Settlement_Area, so the
value of any parent node is the sum of its Settlement_Areas through ``geographic_closure``.
Unlocated Incidents have facts without a Settlement_Area and count only in the unlocated
bucket. Budget_Allocation split amounts are copied into ``dashboard_budget_fact`` at the unit
they were recorded against; the amounts recorded against a Settlement_Area are its leaf
``budget allocation`` value.

**How it is kept current (3.14, 8.6).** Three paths, each idempotent because it recomputes from
the operational tables rather than applying event payloads:

* Events. :meth:`~DashboardAggregationService.on_status_changed`,
  :meth:`~DashboardAggregationService.on_work_order_event` and
  :meth:`~DashboardAggregationService.on_budget_recorded` refresh the Incidents or the Authority
  named by an Incident-status-change, Work_Order-closed or budget event as soon as it arrives.
* The pending queue. Triggers on ``incident`` and ``spend_line`` record every changed Incident in
  ``dashboard_pending_incident`` inside the writer's transaction, so no change depends on an
  event being delivered. :meth:`~DashboardAggregationService.refresh` (Beat, every 60 s) drains
  it, rebuilds a Campaign when its status changed (activation builds it from the Campaign
  Incident rule, close rebuilds it from the frozen Campaign Incidents while keeping the unlocated
  bucket and Budget_Allocation figures as they stood), and refreshes the Budget_Allocation
  figures of active Campaigns.
* After a sweep that left nothing behind, ``dashboard_campaign_state.refreshed_at`` of every
  active Campaign is set to the time the sweep started: every change committed before then is
  included. It is the "last updated" time shown with the Campaign_Metrics, and lags the
  operational tables by about one sweep interval, well inside 15 minutes.

Writes to one Campaign's read tables are serialised by a transaction-level advisory lock on the
Campaign, taken in Campaign order when one transaction touches several.

**Reconciliation.** :meth:`~DashboardAggregationService.reconcile` (Beat, hourly) runs a sweep,
then for every built Campaign compares the stored facts with :data:`~queries.FACT_SOURCE`, the
stored leaf, unlocated and filtered aggregates with the values recomputed from the stored facts,
and (active Campaigns) the budget facts with the Budget_Allocations. On any mismatch it rebuilds
the Campaign and raises one ``dashboard_reconciliation_alert`` with the mismatch counts and
samples, recorded in the Audit_Log and delivered to the pluggable
:class:`ReconciliationNotifier`; :meth:`~DashboardAggregationService.deliver_alerts` (Beat) retries
delivery until accepted.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, audited_transaction
from roadfix_common.clock import to_sast
from roadfix_common.domain import CampaignStatus, DashboardMetric, DomainModel
from roadfix_common.events import IncidentStatusChanged
from roadfix_common.finance_events import BudgetAllocationRecorded
from roadfix_common.work_order_events import WorkOrderClosed, WorkOrderEvent
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_dashboard_aggregation import queries as q
from roadfix_dashboard_aggregation.metrics import IncidentFact
from roadfix_dashboard_aggregation.road_length import RoadLengthRefreshResult, refresh_road_lengths

logger = logging.getLogger(__name__)

DASHBOARD_ACTOR = "dashboard_aggregation"
ALERT_RECORD_TYPE = "dashboard_reconciliation_alert"
DEFAULT_BATCH_SIZE = 500
MISMATCH_SAMPLE_SIZE = 10
_ACTIVE = CampaignStatus.ACTIVE.value
_CLOSED = CampaignStatus.CLOSED.value
_BUILT = (_ACTIVE, _CLOSED)


# --- Results and models -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IncidentRefreshResult:
    campaigns: int
    """Campaigns whose read tables were updated incrementally."""
    rebuilt: int
    """Campaigns rebuilt instead because their status changed since they were built."""


@dataclass(frozen=True, slots=True)
class RefreshSweepResult:
    rebuilt: int
    budget_campaigns: int
    """Active Campaigns whose Budget_Allocation figures changed."""
    incidents: int
    """Pending Incidents processed."""
    failed: int
    refreshed: bool
    """True when nothing was left behind and the last-updated time of active Campaigns advanced."""


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    campaigns: int
    mismatched: int
    alerts: int


@dataclass(frozen=True, slots=True)
class DeliverySweepResult:
    delivered: int
    failed: int


class AggregateState(DomainModel):
    """What the read tables of a Campaign were built for and how current they are."""

    campaign_id: UUID
    campaign_status: CampaignStatus
    built_at: datetime
    refreshed_at: datetime
    """Last-updated time of the Campaign_Metrics (3.14)."""
    reconciled_at: datetime | None


class ReconciliationAlert(DomainModel):
    """Read tables of a Campaign that did not match what they are derived from."""

    alert_id: int
    campaign_id: UUID
    raised_at: datetime
    mismatch_count: int
    mismatches: dict[str, Any]
    """Per kind: ``count`` and ``sample``."""
    repaired: bool

    @property
    def message(self) -> str:
        kinds = ", ".join(f"{kind}: {detail['count']}" for kind, detail in sorted(self.mismatches.items()))
        outcome = "rebuilt" if self.repaired else "NOT rebuilt"
        return (
            f"Campaign_Metrics of Campaign {self.campaign_id} did not reconcile at"
            f" {self.raised_at.isoformat()} ({kinds}); the read tables were {outcome}."
        )


@runtime_checkable
class ReconciliationNotifier(Protocol):
    """Delivers reconciliation alerts to the Platform operators. Raise to have delivery retried."""

    def notify(self, alert: ReconciliationAlert) -> None: ...


class InMemoryReconciliationNotifier:
    """Keeps delivered alerts in memory; the default and the test double."""

    def __init__(self) -> None:
        self.alerts: list[ReconciliationAlert] = []

    def notify(self, alert: ReconciliationAlert) -> None:
        self.alerts.append(alert)


# --- SQL --------------------------------------------------------------------------------------

_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")
_CAMPAIGN_STATES = text(
    "SELECT c.id, c.status, s.campaign_status FROM campaign c"
    " LEFT JOIN dashboard_campaign_state s ON s.campaign_id = c.id WHERE c.id = ANY(CAST(:ids AS uuid[]))"
)
_CAMPAIGN_STATE = text(
    "SELECT c.status, s.campaign_status FROM campaign c"
    " LEFT JOIN dashboard_campaign_state s ON s.campaign_id = c.id WHERE c.id = :campaign_id"
)
_DUE_REBUILDS = text(
    f"""
    SELECT c.id FROM campaign c LEFT JOIN dashboard_campaign_state s ON s.campaign_id = c.id
    WHERE (c.status IN ('{_ACTIVE}', '{_CLOSED}') AND (s.campaign_id IS NULL OR s.campaign_status <> c.status))
       OR (c.status NOT IN ('{_ACTIVE}', '{_CLOSED}') AND s.campaign_id IS NOT NULL)
    ORDER BY c.starts_at, c.id
    """
)
_BUILT_CAMPAIGNS = text(
    "SELECT c.id, c.status FROM campaign c"
    " JOIN dashboard_campaign_state s ON s.campaign_id = c.id AND s.campaign_status = c.status"
    " WHERE c.status = ANY(CAST(:statuses AS text[])) ORDER BY c.id"
)
_AFFECTED = text(q.AFFECTED_CAMPAIGNS)

_PENDING_FOR = text(
    "SELECT incident_id, change_seq FROM dashboard_pending_incident WHERE incident_id = ANY(CAST(:ids AS uuid[]))"
)
_DELETE_PENDING = text(
    "DELETE FROM dashboard_pending_incident p"
    " USING unnest(CAST(:ids AS uuid[]), CAST(:seqs AS bigint[])) AS d(incident_id, change_seq)"
    " WHERE p.incident_id = d.incident_id AND p.change_seq = d.change_seq"
)
_PENDING_MAX = text("SELECT max(change_seq) FROM dashboard_pending_incident")
_PENDING_PAGE = text(
    "SELECT incident_id, change_seq FROM dashboard_pending_incident"
    " WHERE change_seq > :after AND change_seq <= :upto ORDER BY change_seq LIMIT :limit"
)

_FACT_UNITS = text(
    "SELECT DISTINCT settlement_area_id FROM dashboard_incident_fact"
    " WHERE campaign_id = :campaign_id AND incident_id = ANY(CAST(:incident_ids AS uuid[]))"
)
_DELETE_INCIDENT_FACTS = text(
    "DELETE FROM dashboard_incident_fact WHERE campaign_id = :campaign_id"
    " AND incident_id = ANY(CAST(:incident_ids AS uuid[])) AND (settlement_area_id IS NOT NULL OR :with_unlocated)"
)
_DELETE_CAMPAIGN_FACTS = text(
    "DELETE FROM dashboard_incident_fact WHERE campaign_id = :campaign_id"
    " AND (settlement_area_id IS NOT NULL OR :with_unlocated)"
)
_INSERT_FACTS = text(q.INSERT_FACTS)

_SAS_FILTER = f"({q.SAS_PARAM} IS NULL OR settlement_area_id = ANY({q.SAS_PARAM}))"
_DELETE_LEAF = text(f"DELETE FROM dashboard_aggregate WHERE campaign_id = :campaign_id AND {_SAS_FILTER}")
_INSERT_LEAF = text(
    "INSERT INTO dashboard_aggregate (campaign_id, settlement_area_id, metric, value, updated_at)"
    f" SELECT {q.CAMPAIGN_PARAM}, e.settlement_area_id, e.metric, e.value, :now FROM ({q.leaf_expected()}) e"
)
_DELETE_FILTERED = text(f"DELETE FROM dashboard_filtered_aggregate WHERE campaign_id = :campaign_id AND {_SAS_FILTER}")
_FILTERED_LIST = ", ".join((*q.FILTERED_KEY, *q.FILTERED_VALUES))
_INSERT_FILTERED = text(
    f"INSERT INTO dashboard_filtered_aggregate (campaign_id, {_FILTERED_LIST}, updated_at)"
    f" SELECT {q.CAMPAIGN_PARAM}, {_FILTERED_LIST}, :now FROM ({q.filtered_expected()}) e"
)
_DELETE_UNLOCATED = text("DELETE FROM dashboard_unlocated_aggregate WHERE campaign_id = :campaign_id")
_INSERT_UNLOCATED = text(
    "INSERT INTO dashboard_unlocated_aggregate (campaign_id, metric, value, updated_at)"
    f" SELECT {q.CAMPAIGN_PARAM}, e.metric, e.value, :now FROM ({q.UNLOCATED_EXPECTED}) e"
)

_BUDGET_LIST = ", ".join(q.BUDGET_COLUMNS)
_BUDGET_DIFF = text(
    f"""
    SELECT DISTINCT geographic_unit_id, is_settlement_area FROM (
        (({q.BUDGET_SOURCE}) EXCEPT ({q.STORED_BUDGET}))
        UNION ALL
        (({q.STORED_BUDGET}) EXCEPT ({q.BUDGET_SOURCE}))
    ) d
    """
)
_DELETE_BUDGET = text(
    "DELETE FROM dashboard_budget_fact WHERE campaign_id = :campaign_id"
    " AND (CAST(:authority_id AS text) IS NULL OR authority_id = CAST(:authority_id AS text))"
)
_INSERT_BUDGET = text(
    f"INSERT INTO dashboard_budget_fact ({_BUDGET_LIST}, refreshed_at)"
    f" SELECT {_BUDGET_LIST}, :now FROM ({q.BUDGET_SOURCE}) b"
)

_UPSERT_STATE = text(
    "INSERT INTO dashboard_campaign_state (campaign_id, campaign_status, built_at, refreshed_at)"
    " VALUES (:campaign_id, :status, :now, :now)"
    " ON CONFLICT (campaign_id) DO UPDATE SET campaign_status = EXCLUDED.campaign_status,"
    " built_at = EXCLUDED.built_at, refreshed_at = EXCLUDED.refreshed_at"
)
_MARK_REFRESHED = text(
    "UPDATE dashboard_campaign_state s SET refreshed_at = GREATEST(s.refreshed_at, :now)"
    f" FROM campaign c WHERE c.id = s.campaign_id AND c.status = '{_ACTIVE}' AND s.campaign_status = '{_ACTIVE}'"
)
_MARK_RECONCILED = text("UPDATE dashboard_campaign_state SET reconciled_at = :now WHERE campaign_id = :campaign_id")
_CLEAR_CAMPAIGN = tuple(
    text(f"DELETE FROM {table} WHERE campaign_id = :campaign_id")
    for table in (
        "dashboard_incident_fact",
        "dashboard_aggregate",
        "dashboard_filtered_aggregate",
        "dashboard_unlocated_aggregate",
        "dashboard_budget_fact",
        "dashboard_campaign_state",
    )
)

_STORED_FACTS = f"{q.STORED_FACTS} AND (settlement_area_id IS NOT NULL OR :with_unlocated)"
_FACT_LIST = ", ".join(q.FACT_COLUMNS)
_FACT_DIFF = text(
    f"""
    SELECT kind, count(*) AS n, (array_agg(incident_id ORDER BY incident_id))[1:{MISMATCH_SAMPLE_SIZE}] AS sample
    FROM (
        SELECT 'incident facts missing or stale' AS kind, e.incident_id
        FROM (SELECT {_FACT_LIST} FROM ({q.FACT_SOURCE}) src EXCEPT {_STORED_FACTS}) e
        UNION ALL
        SELECT 'incident facts unexpected or stale', s.incident_id
        FROM ({_STORED_FACTS} EXCEPT SELECT {_FACT_LIST} FROM ({q.FACT_SOURCE}) src) s
    ) d
    GROUP BY kind
    """
)
_LEAF_DIFF = text(
    f"""
    SELECT COALESCE(e.settlement_area_id, a.settlement_area_id) AS settlement_area_id,
           COALESCE(e.metric, a.metric) AS metric, e.value AS expected, a.value AS stored
    FROM ({q.leaf_expected()}) e
    FULL JOIN (SELECT settlement_area_id, metric, value FROM dashboard_aggregate WHERE campaign_id = :campaign_id) a
      ON a.settlement_area_id = e.settlement_area_id AND a.metric = e.metric
    WHERE e.value IS DISTINCT FROM a.value
    ORDER BY 1, 2
    """
)
_UNLOCATED_DIFF = text(
    f"""
    SELECT COALESCE(e.metric, a.metric) AS metric, e.value AS expected, a.value AS stored
    FROM ({q.UNLOCATED_EXPECTED}) e
    FULL JOIN (SELECT metric, value FROM dashboard_unlocated_aggregate WHERE campaign_id = :campaign_id) a
      ON a.metric = e.metric
    WHERE e.value IS DISTINCT FROM a.value
    ORDER BY 1
    """
)
_STORED_FILTERED = f"SELECT {_FILTERED_LIST} FROM dashboard_filtered_aggregate WHERE campaign_id = :campaign_id"
_FILTERED_DIFF = text(
    f"""
    SELECT count(*) AS n, (array_agg(DISTINCT settlement_area_id))[1:{MISMATCH_SAMPLE_SIZE}] AS sample FROM (
        (({q.filtered_expected()}) EXCEPT ({_STORED_FILTERED}))
        UNION ALL
        (({_STORED_FILTERED}) EXCEPT ({q.filtered_expected()}))
    ) d
    """
)

_INSERT_ALERT = text(
    "INSERT INTO dashboard_reconciliation_alert (campaign_id, raised_at, mismatch_count, mismatches, repaired)"
    " VALUES (:campaign_id, :now, :count, CAST(:mismatches AS jsonb), :repaired) RETURNING id"
)
_PENDING_ALERTS = text(
    "SELECT id, campaign_id, raised_at, mismatch_count, mismatches, repaired FROM dashboard_reconciliation_alert"
    " WHERE delivered_at IS NULL ORDER BY raised_at, id LIMIT :limit FOR UPDATE SKIP LOCKED"
)
_ALERT_DELIVERED = text(
    "UPDATE dashboard_reconciliation_alert SET delivered_at = :now, attempts = attempts + 1, last_error = NULL"
    " WHERE id = :id"
)
_ALERT_FAILED = text(
    "UPDATE dashboard_reconciliation_alert SET attempts = attempts + 1, last_error = :error WHERE id = :id"
)

_STATE = text(
    "SELECT campaign_id, campaign_status, built_at, refreshed_at, reconciled_at FROM dashboard_campaign_state"
    " WHERE campaign_id = :campaign_id"
)
_LEAF = text("SELECT settlement_area_id, metric, value FROM dashboard_aggregate WHERE campaign_id = :campaign_id")
_UNLOCATED = text("SELECT metric, value FROM dashboard_unlocated_aggregate WHERE campaign_id = :campaign_id")
_FACTS = text(
    f"SELECT {_FACT_LIST} FROM dashboard_incident_fact WHERE campaign_id = :campaign_id ORDER BY reported_at, incident_id"
)


def _lock(connection: Connection, campaign_id: UUID) -> None:
    connection.execute(_LOCK, {"key": f"dashboard:{campaign_id}"})


def _alert(row: Any) -> ReconciliationAlert:
    return ReconciliationAlert(
        alert_id=row.id,
        campaign_id=row.campaign_id,
        raised_at=to_sast(row.raised_at),
        mismatch_count=row.mismatch_count,
        mismatches=row.mismatches,
        repaired=row.repaired,
    )


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


class DashboardAggregationService:
    """Maintains and reconciles the Campaign_Metrics read tables (see the module docstring)."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        audit: AuditLog,
        *,
        notifier: ReconciliationNotifier | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        self._factory = session_factory
        self._audit = audit
        self.notifier: ReconciliationNotifier = notifier if notifier is not None else InMemoryReconciliationNotifier()
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._audit

    # -- event handlers ------------------------------------------------------------------------

    def on_status_changed(self, event: IncidentStatusChanged) -> None:
        """:data:`~roadfix_common.events.StatusChangeHandler`: refresh the changed Incident."""
        ids = [event.incident_id]
        if event.surviving_incident_id is not None:
            ids.append(event.surviving_incident_id)
        self.refresh_incidents(ids)

    def on_work_order_event(self, event: WorkOrderEvent) -> None:
        """:data:`~roadfix_common.work_order_events.WorkOrderEventHandler`: refresh the repaired Incidents."""
        if isinstance(event, WorkOrderClosed):
            self.refresh_incidents([line.incident_id for line in event.lines])

    def on_budget_recorded(self, event: BudgetAllocationRecorded) -> None:
        """:data:`~roadfix_common.finance_events.BudgetEventHandler`: refresh the Authority's budget figures."""
        self.refresh_budgets(event.authority_id)

    # -- incremental refresh ------------------------------------------------------------------

    def refresh_incidents(self, incident_ids: Iterable[UUID]) -> IncidentRefreshResult:
        """Recompute the facts of these Incidents in every Campaign that includes, or included,
        them, and the aggregates of the Settlement_Areas (and unlocated bucket) they touch.

        A Campaign whose status changed since it was built is rebuilt instead. Removes the
        Incidents' pending-queue entries that were seen before the work started.
        """
        ids = sorted(set(incident_ids))
        if not ids:
            return IncidentRefreshResult(campaigns=0, rebuilt=0)
        now = self._audit.clock.now()
        rebuild: list[UUID] = []
        refreshed = 0
        with self._factory() as session, session.begin():
            connection = session.connection()
            seen = connection.execute(_PENDING_FOR, {"ids": ids}).all()
            affected = connection.execute(
                _AFFECTED, {"campaign_id": None, "incident_ids": ids, "unlocated_statuses": [_ACTIVE]}
            ).scalars().all()
            states = connection.execute(_CAMPAIGN_STATES, {"ids": list(affected)}).all() if affected else []
            for row in sorted(states, key=lambda r: r.id):
                if row.status not in _BUILT:
                    continue
                if row.campaign_status != row.status:
                    rebuild.append(row.id)
                    continue
                _lock(connection, row.id)
                self._refresh_campaign_incidents(connection, row.id, row.status, ids, now)
                refreshed += 1
            if seen:
                connection.execute(
                    _DELETE_PENDING, {"ids": [r.incident_id for r in seen], "seqs": [r.change_seq for r in seen]}
                )
        for campaign_id in rebuild:
            self.rebuild_campaign(campaign_id)
        return IncidentRefreshResult(campaigns=refreshed, rebuilt=len(rebuild))

    def _refresh_campaign_incidents(
        self, connection: Connection, campaign_id: UUID, status: str, ids: Sequence[UUID], now: datetime
    ) -> None:
        params = {"campaign_id": campaign_id, "incident_ids": list(ids)}
        before = set(connection.execute(_FACT_UNITS, params).scalars())
        # A closed Campaign keeps its unlocated bucket as it stood at close.
        active = status == _ACTIVE
        connection.execute(_DELETE_INCIDENT_FACTS, {**params, "with_unlocated": active})
        connection.execute(_INSERT_FACTS, {**params, "unlocated_statuses": [_ACTIVE], "now": now})
        after = set(connection.execute(_FACT_UNITS, params).scalars())
        touched = before | after
        units = sorted(u for u in touched if u is not None)
        if units:
            self._recompute_leaves(connection, campaign_id, units, now)
        if None in touched:
            self._recompute_unlocated(connection, campaign_id, now)

    def _recompute_leaves(
        self, connection: Connection, campaign_id: UUID, units: Sequence[str] | None, now: datetime, *, filtered: bool = True
    ) -> None:
        params = {"campaign_id": campaign_id, "settlement_area_ids": None if units is None else list(units), "now": now}
        connection.execute(_DELETE_LEAF, params)
        connection.execute(_INSERT_LEAF, params)
        if filtered:
            connection.execute(_DELETE_FILTERED, params)
            connection.execute(_INSERT_FILTERED, params)

    def _recompute_unlocated(self, connection: Connection, campaign_id: UUID, now: datetime) -> None:
        params = {"campaign_id": campaign_id, "now": now}
        connection.execute(_DELETE_UNLOCATED, params)
        connection.execute(_INSERT_UNLOCATED, params)

    def _refresh_budget(
        self, connection: Connection, campaign_id: UUID, authority_id: str | None, now: datetime
    ) -> bool:
        """Copy the Campaign's Budget_Allocation splits if they changed; True when they did."""
        params = {"campaign_id": campaign_id, "authority_id": authority_id}
        changed = connection.execute(_BUDGET_DIFF, params).all()
        if not changed:
            return False
        connection.execute(_DELETE_BUDGET, params)
        connection.execute(_INSERT_BUDGET, {**params, "now": now})
        units = sorted({r.geographic_unit_id for r in changed if r.is_settlement_area})
        if units:
            self._recompute_leaves(connection, campaign_id, units, now, filtered=False)
        return True

    def refresh_budgets(self, authority_id: str | None = None) -> int:
        """Refresh the Budget_Allocation figures of every built active Campaign (of one Authority
        when given); returns the number of Campaigns whose figures changed."""
        now = self._audit.clock.now()
        with self._factory() as session:
            campaigns = session.execute(_BUILT_CAMPAIGNS, {"statuses": [_ACTIVE]}).all()
        changed = 0
        for row in campaigns:
            with self._factory() as session, session.begin():
                connection = session.connection()
                _lock(connection, row.id)
                state = connection.execute(_CAMPAIGN_STATE, {"campaign_id": row.id}).one_or_none()
                if state is None or state.status != _ACTIVE or state.campaign_status != _ACTIVE:
                    continue
                changed += self._refresh_budget(connection, row.id, authority_id, now)
        return changed

    # -- full build ----------------------------------------------------------------------------

    def rebuild_campaign(self, campaign_id: UUID) -> AggregateState | None:
        """Rebuild every read table of the Campaign for its current status.

        Active: from the Campaign Incident rule and the Budget_Allocations. Closed: the located
        facts from the frozen Campaign Incidents; the unlocated bucket and budget facts are kept
        as they stood while the Campaign was active (computed now if it was never built).
        Scheduled or deleted: the read tables are cleared and ``None`` returned.
        """
        now = self._audit.clock.now()
        with self._factory() as session, session.begin():
            connection = session.connection()
            _lock(connection, campaign_id)
            row = connection.execute(_CAMPAIGN_STATE, {"campaign_id": campaign_id}).one_or_none()
            if row is None or row.status not in _BUILT:
                for statement in _CLEAR_CAMPAIGN:
                    connection.execute(statement, {"campaign_id": campaign_id})
                return None
            first_build = row.campaign_status is None
            fresh = row.status == _ACTIVE or first_build
            connection.execute(_DELETE_CAMPAIGN_FACTS, {"campaign_id": campaign_id, "with_unlocated": fresh})
            connection.execute(
                _INSERT_FACTS,
                {
                    "campaign_id": campaign_id,
                    "incident_ids": None,
                    "unlocated_statuses": [row.status] if fresh else [],
                    "now": now,
                },
            )
            if fresh:
                self._refresh_budget(connection, campaign_id, None, now)
            self._recompute_leaves(connection, campaign_id, None, now)
            self._recompute_unlocated(connection, campaign_id, now)
            connection.execute(_UPSERT_STATE, {"campaign_id": campaign_id, "status": row.status, "now": now})
            state = connection.execute(_STATE, {"campaign_id": campaign_id}).one()
        logger.info("dashboard read tables of Campaign %s rebuilt for status %s", campaign_id, row.status)
        return _state(state)

    # -- sweep ---------------------------------------------------------------------------------

    def refresh(self) -> RefreshSweepResult:
        """Beat sweep: rebuild Campaigns whose status changed, refresh active Campaigns'
        Budget_Allocation figures, drain the pending queue, then advance the last-updated time."""
        now = self._audit.clock.now()
        failed = rebuilt = 0
        with self._factory() as session:
            due = session.execute(_DUE_REBUILDS).scalars().all()
        for campaign_id in due:
            try:
                self.rebuild_campaign(campaign_id)
                rebuilt += 1
            except Exception:
                logger.exception("rebuild of the dashboard tables of Campaign %s failed; the next sweep retries", campaign_id)
                failed += 1
        try:
            budget_campaigns = self.refresh_budgets()
        except Exception:
            logger.exception("Budget_Allocation refresh failed; the next sweep retries")
            budget_campaigns = 0
            failed += 1
        incidents, drain_failed = self._drain_pending()
        failed += drain_failed
        if failed == 0:
            with self._factory() as session, session.begin():
                session.execute(_MARK_REFRESHED, {"now": now})
        return RefreshSweepResult(
            rebuilt=rebuilt, budget_campaigns=budget_campaigns, incidents=incidents, failed=failed, refreshed=failed == 0
        )

    def _drain_pending(self) -> tuple[int, int]:
        with self._factory() as session:
            upto = session.execute(_PENDING_MAX).scalar_one_or_none()
        if upto is None:
            return 0, 0
        processed = failed = 0
        after = 0
        while True:
            with self._factory() as session:
                page = session.execute(
                    _PENDING_PAGE, {"after": after, "upto": upto, "limit": self._batch_size}
                ).all()
            if not page:
                break
            after = page[-1].change_seq
            ids = [r.incident_id for r in page]
            try:
                self.refresh_incidents(ids)
            except Exception:
                logger.warning("refresh of %d pending Incidents failed; retrying one by one", len(ids), exc_info=True)
                for incident_id in ids:
                    try:
                        self.refresh_incidents([incident_id])
                    except Exception:
                        logger.exception("refresh of Incident %s failed; the next sweep retries", incident_id)
                        failed += 1
            processed += len(ids)
        return processed, failed

    # -- reconciliation ------------------------------------------------------------------------

    def mismatches(self, campaign_id: UUID) -> dict[str, dict[str, Any]]:
        """What in the Campaign's read tables does not match what it is derived from, by kind
        (``count`` and ``sample``); empty when everything reconciles."""
        with self._factory() as session:
            connection = session.connection()
            row = connection.execute(_CAMPAIGN_STATE, {"campaign_id": campaign_id}).one_or_none()
            if row is None or row.campaign_status is None or row.campaign_status != row.status:
                return {}
            return self._mismatches(connection, campaign_id, row.status)

    def _mismatches(self, connection: Connection, campaign_id: UUID, status: str) -> dict[str, dict[str, Any]]:
        active = status == _ACTIVE
        found: dict[str, dict[str, Any]] = {}
        facts = connection.execute(
            _FACT_DIFF,
            {
                "campaign_id": campaign_id,
                "incident_ids": None,
                "unlocated_statuses": [_ACTIVE] if active else [],
                "with_unlocated": active,
            },
        ).all()
        for row in facts:
            found[row.kind] = {"count": row.n, "sample": _jsonable(row.sample)}
        params = {"campaign_id": campaign_id, "settlement_area_ids": None}
        leaves = connection.execute(_LEAF_DIFF, params).all()
        if leaves:
            found["leaf aggregates"] = {
                "count": len(leaves),
                "sample": [
                    {"settlement_area_id": r.settlement_area_id, "metric": r.metric, "expected": _jsonable(r.expected),
                     "stored": _jsonable(r.stored)}
                    for r in leaves[:MISMATCH_SAMPLE_SIZE]
                ],
            }
        unlocated = connection.execute(_UNLOCATED_DIFF, params).all()
        if unlocated:
            found["unlocated aggregates"] = {
                "count": len(unlocated),
                "sample": [
                    {"metric": r.metric, "expected": _jsonable(r.expected), "stored": _jsonable(r.stored)}
                    for r in unlocated[:MISMATCH_SAMPLE_SIZE]
                ],
            }
        filtered = connection.execute(_FILTERED_DIFF, params).one()
        if filtered.n:
            found["filtered aggregates"] = {"count": filtered.n, "sample": list(filtered.sample or [])}
        if active:
            budget = connection.execute(_BUDGET_DIFF, {"campaign_id": campaign_id, "authority_id": None}).all()
            if budget:
                found["budget facts"] = {
                    "count": len(budget),
                    "sample": sorted({r.geographic_unit_id for r in budget})[:MISMATCH_SAMPLE_SIZE],
                }
        return found

    def reconcile(self) -> ReconciliationResult:
        """Beat job: sweep, then reconcile every built Campaign; rebuild and alert on mismatches."""
        self.refresh()
        with self._factory() as session:
            campaigns = session.execute(_BUILT_CAMPAIGNS, {"statuses": list(_BUILT)}).all()
        mismatched = alerts = 0
        for row in campaigns:
            try:
                found = self.mismatches(row.id)
                if found:
                    mismatched += 1
                    alerts += self._raise_alert(row.id, found)
                now = self._audit.clock.now()
                with self._factory() as session, session.begin():
                    session.execute(_MARK_RECONCILED, {"campaign_id": row.id, "now": now})
            except Exception:
                logger.exception("reconciliation of Campaign %s failed; the next run retries", row.id)
        if alerts:
            self.deliver_alerts()
        return ReconciliationResult(campaigns=len(campaigns), mismatched=mismatched, alerts=alerts)

    def _raise_alert(self, campaign_id: UUID, found: dict[str, dict[str, Any]]) -> int:
        logger.error("dashboard read tables of Campaign %s do not reconcile: %s", campaign_id, found)
        try:
            self.rebuild_campaign(campaign_id)
            repaired = True
        except Exception:
            logger.exception("rebuild of Campaign %s after a reconciliation mismatch failed", campaign_id)
            repaired = False
        count = sum(int(detail["count"]) for detail in found.values())
        with audited_transaction(self._factory, self._audit) as tx:
            now = self._audit.clock.now()
            alert_id = tx.session.execute(
                _INSERT_ALERT,
                {
                    "campaign_id": campaign_id,
                    "now": now,
                    "count": count,
                    "mismatches": json.dumps(found, sort_keys=True),
                    "repaired": repaired,
                },
            ).scalar_one()
            tx.record(
                AuditRecord(
                    actor=DASHBOARD_ACTOR,
                    action_type=AuditActionType.CREATE,
                    record_type=ALERT_RECORD_TYPE,
                    record_id=str(alert_id),
                    new_value={
                        "campaign_id": campaign_id,
                        "mismatch_count": count,
                        "mismatches": {kind: detail["count"] for kind, detail in found.items()},
                        "repaired": repaired,
                    },
                )
            )
        return 1

    def deliver_alerts(self, limit: int | None = None) -> DeliverySweepResult:
        """Beat sweep: hand undelivered reconciliation alerts to the notifier."""
        delivered = failed = 0
        with self._factory() as session, session.begin():
            rows = session.execute(_PENDING_ALERTS, {"limit": limit or self._batch_size}).all()
            for row in rows:
                alert = _alert(row)
                try:
                    self.notifier.notify(alert)
                except Exception as exc:
                    logger.warning("delivery of reconciliation alert %s failed: %s", alert.alert_id, exc)
                    session.execute(_ALERT_FAILED, {"id": alert.alert_id, "error": str(exc)[:500]})
                    failed += 1
                    continue
                session.execute(_ALERT_DELIVERED, {"id": alert.alert_id, "now": self._audit.clock.now()})
                delivered += 1
        return DeliverySweepResult(delivered=delivered, failed=failed)

    # -- paved road length (revision 0018) ------------------------------------------------------

    def refresh_road_lengths(self) -> RoadLengthRefreshResult:
        """Beat job: re-measure the paved road length of every Settlement_Area (3.11)."""
        return refresh_road_lengths(self._factory, self._audit.clock.now())

    # -- reads (for the metrics API and the Authority_Dashboard) --------------------------------

    def state(self, campaign_id: UUID) -> AggregateState | None:
        """Build status and last-updated time of the Campaign's read tables; ``None`` if not built."""
        with self._factory() as session:
            row = session.execute(_STATE, {"campaign_id": campaign_id}).one_or_none()
        return None if row is None else _state(row)

    def leaf_metrics(self, campaign_id: UUID) -> dict[str, dict[DashboardMetric, Decimal]]:
        """Stored additive metrics per Settlement_Area."""
        result: dict[str, dict[DashboardMetric, Decimal]] = {}
        with self._factory() as session:
            for row in session.execute(_LEAF, {"campaign_id": campaign_id}):
                result.setdefault(row.settlement_area_id, {})[DashboardMetric(row.metric)] = row.value
        return result

    def unlocated_metrics(self, campaign_id: UUID) -> dict[DashboardMetric, Decimal]:
        """Stored additive metrics of the Campaign's unlocated bucket."""
        with self._factory() as session:
            rows = session.execute(_UNLOCATED, {"campaign_id": campaign_id}).all()
        return {DashboardMetric(r.metric): r.value for r in rows}

    def facts(self, campaign_id: UUID) -> list[IncidentFact]:
        """Stored per-Incident facts of the Campaign, oldest report first."""
        with self._factory() as session:
            rows = session.execute(_FACTS, {"campaign_id": campaign_id}).mappings().all()
        return [IncidentFact.model_validate(dict(row)) for row in rows]


def _state(row: Any) -> AggregateState:
    return AggregateState(
        campaign_id=row.campaign_id,
        campaign_status=CampaignStatus(row.campaign_status),
        built_at=to_sast(row.built_at),
        refreshed_at=to_sast(row.refreshed_at),
        reconciled_at=None if row.reconciled_at is None else to_sast(row.reconciled_at),
    )


__all__ = [
    "ALERT_RECORD_TYPE",
    "DASHBOARD_ACTOR",
    "AggregateState",
    "DashboardAggregationService",
    "DeliverySweepResult",
    "InMemoryReconciliationNotifier",
    "IncidentRefreshResult",
    "ReconciliationAlert",
    "ReconciliationNotifier",
    "ReconciliationResult",
    "RefreshSweepResult",
]
