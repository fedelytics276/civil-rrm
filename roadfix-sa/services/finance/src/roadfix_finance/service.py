"""Budget_Allocations, Spend, cost per repair and the one-time budget alerts (Requirements 12.1-12.9).

:class:`FinanceService` holds the logic; :mod:`roadfix_finance.api` and :mod:`roadfix_finance.tasks`
only call it. "Now" comes from the Audit_Log clock. Every write takes a ``FOR NO KEY UPDATE``
lock on the Authority row first, which serialises the Finance_Module writes of one Authority
(Budget_Allocations, Spend, alerts) without blocking inserts that reference the Authority.

**Financial years (12.4).** ``authority.financial_year_start_month`` (revision 0015) is April
or July; :func:`~roadfix_finance.rules.financial_year_of` maps a SAST date to the financial year,
keyed by the calendar year it starts in.

**Budget_Allocation (12.1-12.3, Property 21).** A Roads_Manager (``budget_allocation:record``,
own Authority) records the amount for a financial year and, optionally, its split across
Geographic_Units. ``splits`` replaces the stored split; leaving it out keeps the stored split,
which must still fit the new amount. The amount and each unit amount are R0.01 to
R999,999,999,999.99 in Rand and cents; each unit is a descendant of (or is) the Authority's
jurisdiction (``authority.geographic_unit_id``, through ``geographic_closure``) and is named
once; the unit amounts sum to at most the amount. Every failing value is reported together
(:class:`BudgetAllocationRejected`) and the stored Budget_Allocation is unchanged. A change is
recorded in the Audit_Log with the previous value, the new value and the actor; recording the
same values again changes nothing.

**Spend (12.4, 12.9, Property 20).** :meth:`FinanceService.on_work_order_closed` handles the
``WorkOrderClosed`` event; because that event is not delivered durably,
:meth:`FinanceService.record_closed_work_orders` (Beat) records every closed Work_Order without a
``finance_work_order`` row. Recording reads the Work_Order back (repair cost per Incident from
``work_order_line``, area from ``repair_record``, geography from ``incident``), so the event and
the sweep give the same result, and is idempotent. It stores one ``spend_line`` per Incident
in the financial year of the closure date, against the Geographic_Unit of the Incident
(Settlement_Area, else Municipality, else Province; none while unlocated, shown as unlocated
Spend). Every Spend figure is a sum of ``spend_line`` rows, so Authority Spend equals the sum of
its Geographic_Unit Spend plus unlocated Spend, and equals the sum of repair costs of its
Work_Orders closed in the year. Geography is taken when the Spend is recorded; a later
relocation of the Incident does not move recorded Spend.

**Warranty rework at R0.** A rework (11.4, 11.7) is closed at R0.00: it adds R0.00 to Spend,
and it is left out of both cost-per-repair divisors (repairs with a cost above R0.00, and
their area), so a re-repaired pothole is neither counted twice nor lowers the cost per square
metre (:func:`~roadfix_finance.rules.repair_totals`).

**Showing Spend (12.5, 12.6).** :meth:`FinanceService.summary` computes Spend, the
Budget_Allocation and Spend as a percentage of it for the Authority and each Geographic_Unit
with Spend or a split, live from ``spend_line``, so the figures are current as soon as the
closure is recorded (on the event, or within one sweep interval). Without a Budget_Allocation
the percentage is ``None`` ("not available"). :meth:`FinanceService.cost_report` gives cost per
repair and per square metre per Authority, Contractor or Geographic_Unit for a financial year.

**Alerts (12.7, 12.8).** When Spend of an Authority first exceeds 90% of the Budget_Allocation
for a financial year (after a closure, or after a Budget_Allocation is lowered below it), one
``finance_alert`` (``budget 90% used``) is raised with the Spend, the Budget_Allocation and the
percentage used. When a Work_Order closes in a financial year without a Budget_Allocation, the
Spend is still recorded, the Authority is flagged "no budget recorded" (shown by
:meth:`FinanceService.summary` and :meth:`FinanceService.no_budget_flags` until a
Budget_Allocation is recorded) and one ``no budget recorded`` alert is raised. Each alert is
unique per Authority, financial year and kind, and queues one ``finance_notification`` for the
Authority's Roads_Manager and one for the War_Room. The rows are the outbox: delivery to the
pluggable :class:`FinanceNotifier` is tried after commit and retried by the Beat sweep until
accepted, well inside 15 minutes.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, computed_field
from roadfix_common.audit import AuditActionType, AuditLog, AuditRecord, audited_transaction
from roadfix_common.auth import AccessControl, Permission, Principal, ResourceRef, ResourceScope
from roadfix_common.clock import to_sast
from roadfix_common.domain import (
    DomainModel,
    FinanceAlertKind,
    FinanceAlertRecipient,
    GeographicLevel,
    WorkOrderStatus,
)
from roadfix_common.work_order_events import WorkOrderClosed, WorkOrderEvent
from roadfix_work_orders.service import WorkOrder, load_work_order
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_finance.rules import (
    MAX_FINANCIAL_YEAR,
    MIN_FINANCIAL_YEAR,
    NOT_AVAILABLE,
    FinancialYear,
    RepairTotals,
    exceeds_alert_threshold,
    financial_year,
    financial_year_of,
    is_budget_amount,
    percentage_used,
    rand,
)

logger = logging.getLogger(__name__)

FINANCE_ACTOR = "finance_module"
BUDGET_ALLOCATION_RECORD_TYPE = "budget_allocation"
SPEND_RECORD_TYPE = "spend"
FINANCE_ALERT_RECORD_TYPE = "finance_alert"
COST_REPORT_RECORD_TYPE = "repair_cost_report"
DEFAULT_BATCH_SIZE = 100
MAX_SPLITS = 1000
ALERT_RECIPIENTS = (FinanceAlertRecipient.ROADS_MANAGER, FinanceAlertRecipient.WAR_ROOM)
_ZERO = Decimal("0.00")
_LEVEL_ORDER = {level: index for index, level in enumerate(GeographicLevel)}


# --- Errors -------------------------------------------------------------------------------------


class FieldError(DomainModel):
    field: str
    message: str


class BudgetAllocationRejected(ValueError):
    """The Budget_Allocation was not stored; ``errors`` names each failing value (12.3)."""

    def __init__(self, errors: Sequence[FieldError]) -> None:
        if not errors:
            raise ValueError("a rejected Budget_Allocation needs at least one error")
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in self.errors))


class AuthorityNotFound(LookupError):
    """No Authority has the identifier."""


class BudgetAllocationNotFound(LookupError):
    """The Authority has no Budget_Allocation for the financial year."""


# --- Input --------------------------------------------------------------------------------------

UnitId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class BudgetSplitIn(BaseModel):
    """The amount of a Budget_Allocation assigned to one Geographic_Unit (12.2)."""

    model_config = ConfigDict(extra="forbid")

    geographic_unit_id: UnitId
    amount: Decimal = Field(allow_inf_nan=False, description="Rand, to the cent")


class BudgetAllocationIn(BaseModel):
    """``PUT /authorities/{authority_id}/budget-allocations/{financial_year}`` body (12.1, 12.2)."""

    model_config = ConfigDict(extra="forbid")

    amount: Decimal = Field(allow_inf_nan=False, description="Budget_Allocation in Rand, to the cent")
    splits: list[BudgetSplitIn] | None = Field(
        None,
        max_length=MAX_SPLITS,
        description="Split across Geographic_Units; replaces the stored split. Leave out to keep it.",
    )


def _field_path(loc: tuple[int | str, ...]) -> str:
    path = ""
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else str(part)
    return path or "body"


def parse_budget_allocation(payload: Any) -> BudgetAllocationIn:
    """The request model, or :class:`BudgetAllocationRejected` naming each malformed field."""
    if isinstance(payload, BudgetAllocationIn):
        return payload
    if not isinstance(payload, Mapping):
        raise BudgetAllocationRejected([FieldError(field="body", message="The Budget_Allocation must be a JSON object.")])
    try:
        return BudgetAllocationIn.model_validate(payload)
    except ValidationError as exc:
        raise BudgetAllocationRejected(
            [FieldError(field=_field_path(tuple(e["loc"])), message=e["msg"]) for e in exc.errors()]
        ) from exc


_AMOUNT_RANGE = "outside R0.01 to R999,999,999,999.99 or not in Rand and cents"


def budget_errors(
    start_year: int,
    amount: Decimal,
    splits: Sequence[BudgetSplitIn],
    within_jurisdiction: Mapping[str, bool],
) -> list[FieldError]:
    """Every failing value of a Budget_Allocation (12.3); empty when it can be stored.

    ``within_jurisdiction`` maps each known Geographic_Unit named in ``splits`` to whether it is
    within the Authority jurisdiction; a unit missing from it does not exist.
    """
    errors: list[FieldError] = []
    if not MIN_FINANCIAL_YEAR <= start_year <= MAX_FINANCIAL_YEAR:
        errors.append(
            FieldError(
                field="financial_year",
                message=f"The financial year {start_year} is outside {MIN_FINANCIAL_YEAR} to {MAX_FINANCIAL_YEAR}",
            )
        )
    amount_ok = is_budget_amount(amount)
    if not amount_ok:
        errors.append(FieldError(field="amount", message=f"The Budget_Allocation R{amount} is {_AMOUNT_RANGE}"))
    seen: set[str] = set()
    splits_ok = True
    for index, split in enumerate(splits):
        unit = split.geographic_unit_id
        if unit in seen:
            errors.append(
                FieldError(
                    field=f"splits[{index}].geographic_unit_id",
                    message=f"The Geographic_Unit {unit} is named more than once",
                )
            )
        elif unit not in within_jurisdiction:
            errors.append(
                FieldError(field=f"splits[{index}].geographic_unit_id", message=f"No Geographic_Unit has identifier {unit}")
            )
        elif not within_jurisdiction[unit]:
            errors.append(
                FieldError(
                    field=f"splits[{index}].geographic_unit_id",
                    message=f"The Geographic_Unit {unit} is outside the Authority jurisdiction",
                )
            )
        seen.add(unit)
        if not is_budget_amount(split.amount):
            splits_ok = False
            errors.append(
                FieldError(
                    field=f"splits[{index}].amount",
                    message=f"The amount R{split.amount} for Geographic_Unit {unit} is {_AMOUNT_RANGE}",
                )
            )
    if amount_ok and splits_ok:
        total = sum((s.amount for s in splits), _ZERO)
        if total > amount:
            errors.append(
                FieldError(
                    field="splits",
                    message=(
                        f"The Geographic_Unit amounts add up to {rand(total)}, more than the Budget_Allocation"
                        f" of {rand(amount)}"
                    ),
                )
            )
    return errors


# --- Models -------------------------------------------------------------------------------------


def _display_pct(value: Decimal | None) -> str:
    return NOT_AVAILABLE if value is None else f"{value}%"


def _display_rand(value: Decimal | None) -> str:
    return NOT_AVAILABLE if value is None else rand(value)


class BudgetSplit(DomainModel):
    geographic_unit_id: str
    name: str
    level: GeographicLevel
    amount: Decimal


class BudgetAllocation(DomainModel):
    """A stored Budget_Allocation and its split (12.1, 12.2)."""

    authority_id: str
    financial_year: FinancialYear
    amount: Decimal
    splits: tuple[BudgetSplit, ...] = ()
    recorded_at: datetime
    recorded_by: str
    updated_at: datetime
    updated_by: str

    @computed_field  # type: ignore[prop-decorator]
    @property
    def unsplit_amount(self) -> Decimal:
        """The part of the amount not assigned to a Geographic_Unit."""
        return self.amount - sum((s.amount for s in self.splits), _ZERO)


class UnitFinance(DomainModel):
    """Spend against budget of one Geographic_Unit for the Authority and financial year (12.5)."""

    geographic_unit_id: str
    name: str
    level: GeographicLevel
    spend: Decimal
    """Spend on the Authority's Incidents in this unit and the units below it."""
    direct_spend: Decimal
    """Spend on Incidents whose own Geographic_Unit is this unit (these add up to the Authority Spend)."""
    budget_allocation: Decimal | None
    """The split amount for this unit, if any."""
    percentage_used: Decimal | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def percentage_used_display(self) -> str:
        return _display_pct(self.percentage_used)


class FinanceSummary(DomainModel):
    """Spend, Budget_Allocation and percentage used of an Authority for a financial year (12.5, 12.8)."""

    authority_id: str
    authority_name: str
    financial_year: FinancialYear
    budget_allocation: Decimal | None
    spend: Decimal
    percentage_used: Decimal | None
    no_budget_recorded: bool
    """Spend was recorded and there is no Budget_Allocation (12.8)."""
    budget_alert_raised_at: datetime | None
    """When Spend first exceeded 90% of the Budget_Allocation (12.7)."""
    unlocated_spend: Decimal
    """Spend on Incidents without a Geographic_Unit."""
    closed_work_orders: int
    units: tuple[UnitFinance, ...]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def percentage_used_display(self) -> str:
        return _display_pct(self.percentage_used)


class SpendLine(DomainModel):
    incident_id: UUID
    geographic_unit_id: str | None
    repair_cost: Decimal
    area_m2: Decimal


class FinanceAlert(DomainModel):
    alert_id: UUID
    kind: FinanceAlertKind
    authority_id: str
    financial_year: int
    raised_at: datetime
    spend: Decimal
    budget_allocation: Decimal | None
    percentage_used: Decimal | None
    work_order_id: UUID | None


class SpendRecorded(DomainModel):
    """The Spend recorded for one closed Work_Order (12.4) and the Authority's position after it."""

    work_order_id: UUID
    authority_id: str
    financial_year: FinancialYear
    total_cost: Decimal
    lines: tuple[SpendLine, ...]
    spend: Decimal
    """Authority Spend for the financial year after this Work_Order."""
    budget_allocation: Decimal | None
    percentage_used: Decimal | None
    alerts: tuple[FinanceAlert, ...] = ()


class CostGrouping(StrEnum):
    AUTHORITY = "authority"
    CONTRACTOR = "contractor"
    GEOGRAPHIC_UNIT = "geographic_unit"


class CostRow(DomainModel):
    """Cost per repair and per square metre of one Authority, Contractor or Geographic_Unit (12.6)."""

    key: str
    name: str | None = None
    spend: Decimal
    repairs: int
    """Repaired Incidents with a repair cost above R0.00."""
    area_m2: Decimal
    """Area repaired by those Incidents."""
    cost_per_repair: Decimal | None
    cost_per_m2: Decimal | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cost_per_repair_display(self) -> str:
        return _display_rand(self.cost_per_repair)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cost_per_m2_display(self) -> str:
        return _display_rand(self.cost_per_m2)


class CostReport(DomainModel):
    group_by: CostGrouping
    financial_year: int
    """Calendar year the financial years start in (each Authority's own start month)."""
    authority_id: str | None
    rows: tuple[CostRow, ...]


class NoBudgetFlag(DomainModel):
    """An Authority flagged "no budget recorded" for a financial year (12.8)."""

    authority_id: str
    authority_name: str
    financial_year: FinancialYear
    spend: Decimal
    flagged_at: datetime | None


@dataclass(frozen=True, slots=True)
class FinanceAlertNotification:
    """One alert for one recipient: the Authority's Roads_Manager or the War_Room (12.7, 12.8)."""

    notification_id: int
    alert_id: UUID
    kind: FinanceAlertKind
    recipient: FinanceAlertRecipient
    authority_id: str
    authority_name: str
    financial_year: FinancialYear
    spend: Decimal
    budget_allocation: Decimal | None
    percentage_used: Decimal | None
    raised_at: datetime
    work_order_id: UUID | None

    @property
    def message(self) -> str:
        year = self.financial_year.label
        if self.kind is FinanceAlertKind.BUDGET_90_PERCENT_USED:
            assert self.budget_allocation is not None
            return (
                f"{self.authority_name}: Spend for financial year {year} is {rand(self.spend)}, which is"
                f" {self.percentage_used}% of the Budget_Allocation of {rand(self.budget_allocation)}."
            )
        return (
            f"{self.authority_name} has no budget recorded for financial year {year}. Spend of"
            f" {rand(self.spend)} was recorded; Spend as a percentage of Budget_Allocation is not available."
        )


@runtime_checkable
class FinanceNotifier(Protocol):
    """Delivers Finance_Module alerts (the Notification_Service once task 14.3 provides it).

    Raise to leave the notification pending for the next sweep; ignore a repeated
    ``notification_id`` (delivery is at least once).
    """

    def notify(self, notification: FinanceAlertNotification) -> None: ...


class InMemoryFinanceNotifier:
    """Keeps delivered notifications in :attr:`notifications`; the default and the test double."""

    def __init__(self) -> None:
        self.notifications: list[FinanceAlertNotification] = []

    def notify(self, notification: FinanceAlertNotification) -> None:
        self.notifications.append(notification)


@dataclass(frozen=True, slots=True)
class SpendSweepResult:
    recorded: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class DeliverySweepResult:
    delivered: int = 0
    failed: int = 0


# --- SQL ----------------------------------------------------------------------------------------


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_AUTHORITY_COLUMNS = "id, name, authority_type, geographic_unit_id, financial_year_start_month"
_AUTHORITY = text(f"SELECT {_AUTHORITY_COLUMNS} FROM authority WHERE id = :id")
_LOCK_AUTHORITY = text(f"SELECT {_AUTHORITY_COLUMNS} FROM authority WHERE id = :id FOR NO KEY UPDATE")
_BUDGET = text(
    "SELECT amount, recorded_at, recorded_by, updated_at, updated_by FROM budget_allocation"
    " WHERE authority_id = :authority_id AND financial_year = :year"
)
_SPLITS = text(
    "SELECT u.geographic_unit_id, g.name, g.level, u.amount FROM budget_allocation_unit u"
    " JOIN geographic_unit g ON g.id = u.geographic_unit_id"
    " WHERE u.authority_id = :authority_id AND u.financial_year = :year ORDER BY u.geographic_unit_id"
)
_UNITS_WITHIN = text(
    """
    SELECT g.id, EXISTS (SELECT 1 FROM geographic_closure c
                         WHERE c.ancestor_id = CAST(:jurisdiction AS text) AND c.descendant_id = g.id)
                 OR g.id = CAST(:jurisdiction AS text) AS within
    FROM geographic_unit g WHERE g.id = ANY(CAST(:ids AS text[]))
    """
)
_UPSERT_BUDGET = text(
    """
    INSERT INTO budget_allocation (authority_id, financial_year, amount, starts_on, ends_on, recorded_at, recorded_by,
                                   updated_at, updated_by)
    VALUES (:authority_id, :year, :amount, :starts_on, :ends_on, :now, :actor, :now, :actor)
    ON CONFLICT (authority_id, financial_year) DO UPDATE SET
        amount = EXCLUDED.amount, starts_on = EXCLUDED.starts_on, ends_on = EXCLUDED.ends_on,
        updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by
    """
)
_DELETE_SPLITS = text(
    "DELETE FROM budget_allocation_unit WHERE authority_id = :authority_id AND financial_year = :year"
)
_INSERT_SPLIT = text(
    "INSERT INTO budget_allocation_unit (authority_id, financial_year, geographic_unit_id, amount)"
    " VALUES (:authority_id, :year, :unit, :amount)"
)
_SPEND_TOTAL = text(
    "SELECT COALESCE(SUM(repair_cost), 0) AS spend, count(DISTINCT work_order_id) AS orders,"
    " COALESCE(SUM(repair_cost) FILTER (WHERE geographic_unit_id IS NULL), 0) AS unlocated"
    " FROM spend_line WHERE authority_id = :authority_id AND financial_year = :year"
)
_RECORDED = text("SELECT 1 FROM finance_work_order WHERE work_order_id = :id")
_UNRECORDED = text(
    f"SELECT o.id FROM work_order o WHERE o.status = {_literal(WorkOrderStatus.CLOSED.value)}"
    " AND NOT EXISTS (SELECT 1 FROM finance_work_order f WHERE f.work_order_id = o.id)"
    " ORDER BY o.closed_at, o.id LIMIT :limit"
)
_SPEND_SOURCE = text(
    """
    SELECT l.incident_id, l.position, l.repair_cost, r.area_m2,
           COALESCE(i.settlement_area_id, i.municipality_id, i.province_id) AS unit_id
    FROM work_order_line l
    JOIN incident i ON i.id = l.incident_id
    LEFT JOIN repair_record r ON r.work_order_id = l.work_order_id AND r.incident_id = l.incident_id
    WHERE l.work_order_id = :id ORDER BY l.position
    """
)
_INSERT_FINANCE_ORDER = text(
    "INSERT INTO finance_work_order (work_order_id, authority_id, financial_year, closed_at, total_cost, line_count,"
    " recorded_at) VALUES (:id, :authority_id, :year, :closed_at, :total, :count, :now)"
)
_INSERT_SPEND_LINE = text(
    """
    INSERT INTO spend_line (work_order_id, incident_id, authority_id, contractor_id, financial_year, closed_at,
                            geographic_unit_id, repair_cost, area_m2)
    VALUES (:work_order_id, :incident_id, :authority_id, :contractor_id, :year, :closed_at, :unit, :cost, :area)
    """
)
_ALERT_COLUMNS = (
    "id, kind, authority_id, financial_year, raised_at, spend, budget_allocation, percentage_used, work_order_id"
)
_INSERT_ALERT = text(
    f"""
    INSERT INTO finance_alert (kind, authority_id, financial_year, raised_at, spend, budget_allocation,
                               percentage_used, work_order_id)
    VALUES (:kind, :authority_id, :year, :now, :spend, :budget, :pct, :work_order_id)
    ON CONFLICT (authority_id, financial_year, kind) DO NOTHING
    RETURNING {_ALERT_COLUMNS}
    """
)
_ALERTS = text(
    f"SELECT {_ALERT_COLUMNS} FROM finance_alert WHERE authority_id = :authority_id AND financial_year = :year"
)
_INSERT_NOTIFICATION = text(
    "INSERT INTO finance_notification (alert_id, recipient, created_at) VALUES (:alert_id, :recipient, :now)"
)
_UNDELIVERED = text(
    """
    SELECT n.id AS notification_id, n.recipient, a.id AS alert_id, a.kind, a.authority_id, a.financial_year,
           a.raised_at, a.spend, a.budget_allocation, a.percentage_used, a.work_order_id,
           au.name AS authority_name, au.financial_year_start_month
    FROM finance_notification n
    JOIN finance_alert a ON a.id = n.alert_id
    JOIN authority au ON au.id = a.authority_id
    WHERE n.delivered_at IS NULL
    ORDER BY n.created_at, n.id LIMIT :limit
    FOR UPDATE OF n SKIP LOCKED
    """
)
_DELIVERED = text(
    "UPDATE finance_notification SET delivered_at = :now, attempts = attempts + 1, last_error = NULL WHERE id = :id"
)
_DELIVERY_FAILED = text(
    "UPDATE finance_notification SET attempts = attempts + 1, last_error = :error WHERE id = :id"
)
_ANCESTORS = """
    JOIN LATERAL (SELECT c.ancestor_id AS unit_id FROM geographic_closure c WHERE c.descendant_id = l.geographic_unit_id
                  UNION SELECT l.geographic_unit_id) a ON l.geographic_unit_id IS NOT NULL
"""
_UNITS = text(
    f"""
    WITH lines AS (
        SELECT geographic_unit_id, repair_cost FROM spend_line
        WHERE authority_id = :authority_id AND financial_year = :year
    ),
    subtree AS (SELECT a.unit_id, SUM(l.repair_cost) AS spend FROM lines l {_ANCESTORS} GROUP BY a.unit_id),
    direct AS (
        SELECT geographic_unit_id AS unit_id, SUM(repair_cost) AS spend FROM lines
        WHERE geographic_unit_id IS NOT NULL GROUP BY geographic_unit_id
    ),
    splits AS (
        SELECT geographic_unit_id AS unit_id, amount FROM budget_allocation_unit
        WHERE authority_id = :authority_id AND financial_year = :year
    ),
    units AS (SELECT unit_id FROM subtree UNION SELECT unit_id FROM splits)
    SELECT g.id, g.name, g.level, COALESCE(s.spend, 0) AS spend, COALESCE(d.spend, 0) AS direct_spend,
           b.amount AS budget
    FROM units u
    JOIN geographic_unit g ON g.id = u.unit_id
    LEFT JOIN subtree s ON s.unit_id = g.id
    LEFT JOIN direct d ON d.unit_id = g.id
    LEFT JOIN splits b ON b.unit_id = g.id
    WHERE d.unit_id IS NOT NULL OR b.unit_id IS NOT NULL OR CAST(:jurisdiction AS text) IS NULL
       OR NOT EXISTS (SELECT 1 FROM geographic_closure j
                      WHERE j.ancestor_id = g.id AND j.descendant_id = CAST(:jurisdiction AS text) AND j.depth > 0)
    """
)
_COST_FILTER = """
    FROM spend_line l
    WHERE l.financial_year = :year
      AND (CAST(:authority_id AS text) IS NULL OR l.authority_id = :authority_id)
      AND (:all_authorities OR l.authority_id = ANY(CAST(:authorities AS text[])))
"""
_COST_TOTALS = (
    "COALESCE(SUM(l.repair_cost), 0) AS spend, count(*) FILTER (WHERE l.repair_cost > 0) AS repairs,"
    " COALESCE(SUM(l.area_m2) FILTER (WHERE l.repair_cost > 0), 0) AS area_m2"
)
_COSTS: dict[CostGrouping, Any] = {
    CostGrouping.AUTHORITY: text(
        f"SELECT l.authority_id AS key, au.name, {_COST_TOTALS} {_COST_FILTER.replace('FROM spend_line l', 'FROM spend_line l JOIN authority au ON au.id = l.authority_id')}"
        " GROUP BY l.authority_id, au.name ORDER BY key"
    ),
    CostGrouping.CONTRACTOR: text(
        f"SELECT CAST(l.contractor_id AS text) AS key, c.name, {_COST_TOTALS} {_COST_FILTER.replace('FROM spend_line l', 'FROM spend_line l JOIN contractor c ON c.id = l.contractor_id')}"
        " GROUP BY l.contractor_id, c.name ORDER BY key"
    ),
    CostGrouping.GEOGRAPHIC_UNIT: text(
        f"SELECT g.id AS key, g.name, {_COST_TOTALS}"
        f" {_COST_FILTER.replace('FROM spend_line l', 'FROM spend_line l ' + _ANCESTORS + ' JOIN geographic_unit g ON g.id = a.unit_id')}"
        " GROUP BY g.id, g.name ORDER BY key"
    ),
}
_NO_BUDGET = text(
    f"""
    SELECT l.authority_id, au.name, au.financial_year_start_month, l.financial_year, SUM(l.repair_cost) AS spend,
           (SELECT a.raised_at FROM finance_alert a WHERE a.authority_id = l.authority_id
              AND a.financial_year = l.financial_year
              AND a.kind = {_literal(FinanceAlertKind.NO_BUDGET_RECORDED.value)}) AS flagged_at
    FROM spend_line l JOIN authority au ON au.id = l.authority_id
    WHERE (CAST(:year AS smallint) IS NULL OR l.financial_year = :year)
      AND (:all_authorities OR l.authority_id = ANY(CAST(:authorities AS text[])))
      AND NOT EXISTS (SELECT 1 FROM budget_allocation b
                      WHERE b.authority_id = l.authority_id AND b.financial_year = l.financial_year)
    GROUP BY l.authority_id, au.name, au.financial_year_start_month, l.financial_year
    ORDER BY l.financial_year, l.authority_id
    """
)


def _alert(row: Any) -> FinanceAlert:
    return FinanceAlert(
        alert_id=row.id,
        kind=FinanceAlertKind(row.kind),
        authority_id=row.authority_id,
        financial_year=row.financial_year,
        raised_at=to_sast(row.raised_at),
        spend=row.spend,
        budget_allocation=row.budget_allocation,
        percentage_used=row.percentage_used,
        work_order_id=row.work_order_id,
    )


def _split_map(splits: Sequence[BudgetSplit] | Sequence[BudgetSplitIn]) -> dict[str, Decimal]:
    return {s.geographic_unit_id: s.amount for s in splits}


def _budget_value(amount: Decimal, splits: Mapping[str, Decimal]) -> dict[str, Any]:
    return {"amount": amount, "splits": {unit: splits[unit] for unit in sorted(splits)}}


# --- Service ------------------------------------------------------------------------------------


class FinanceService:
    """Records Budget_Allocations and Spend, reports spend against budget and cost per repair."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        access: AccessControl,
        *,
        notifier: FinanceNotifier | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        self._factory = factory
        self._access = access
        self.notifier: FinanceNotifier = notifier if notifier is not None else InMemoryFinanceNotifier()
        self._batch_size = batch_size

    @property
    def audit(self) -> AuditLog:
        return self._access.audit

    # -- access ----------------------------------------------------------------------------------

    def _authorize(self, principal: Principal, permission: Permission, record_type: str, authority_id: str, record_id: str) -> None:
        resource = ResourceRef(record_type, record_id, ResourceScope(authority_id=authority_id))
        self._access.require(principal, permission, resource)
        self._access.authorize(principal, permission, resource)

    @staticmethod
    def _authority(connection: Connection, authority_id: str, *, lock: bool = False) -> Any:
        row = connection.execute(_LOCK_AUTHORITY if lock else _AUTHORITY, {"id": authority_id}).one_or_none()
        if row is None:
            raise AuthorityNotFound(f"No Authority has identifier {authority_id}")
        return row

    # -- Budget_Allocation (12.1-12.3) -----------------------------------------------------------

    def record_budget_allocation(
        self, principal: Principal, authority_id: str, start_year: int, payload: Any
    ) -> BudgetAllocation:
        """Store the Budget_Allocation of the Roads_Manager's Authority for a financial year.

        Raises ``AccessDenied``, :class:`BudgetAllocationRejected`, :class:`AuthorityNotFound` or
        ``AuditWriteError``.
        """
        record_id = f"{authority_id}:{start_year}"
        self._authorize(
            principal, Permission.BUDGET_ALLOCATION_RECORD, BUDGET_ALLOCATION_RECORD_TYPE, authority_id, record_id
        )
        request = parse_budget_allocation(payload)
        try:
            with audited_transaction(self._factory, self.audit) as tx:
                connection = tx.session.connection()
                now = self.audit.clock.now()
                authority = self._authority(connection, authority_id, lock=True)
                previous = self._load_budget(connection, authority, start_year)
                splits: Sequence[BudgetSplitIn | BudgetSplit] = (
                    request.splits if request.splits is not None else (() if previous is None else previous.splits)
                )
                split_in = [BudgetSplitIn(geographic_unit_id=s.geographic_unit_id, amount=s.amount) for s in splits]
                within = {
                    row.id: row.within
                    for row in connection.execute(
                        _UNITS_WITHIN,
                        {"jurisdiction": authority.geographic_unit_id, "ids": [s.geographic_unit_id for s in split_in]},
                    )
                }
                errors = budget_errors(start_year, request.amount, split_in, within)
                if errors:
                    raise BudgetAllocationRejected(errors)
                year = financial_year(start_year, authority.financial_year_start_month)
                new_value = _budget_value(request.amount, _split_map(split_in))
                old_value = None if previous is None else _budget_value(previous.amount, _split_map(previous.splits))
                if old_value == new_value:
                    raise _Unchanged(previous)
                params = {"authority_id": authority_id, "year": start_year}
                connection.execute(
                    _UPSERT_BUDGET,
                    {
                        **params,
                        "amount": request.amount,
                        "starts_on": year.starts_on,
                        "ends_on": year.ends_on,
                        "now": now,
                        "actor": principal.subject,
                    },
                )
                connection.execute(_DELETE_SPLITS, params)
                for split in split_in:
                    connection.execute(_INSERT_SPLIT, {**params, "unit": split.geographic_unit_id, "amount": split.amount})
                tx.record(
                    AuditRecord(
                        actor=principal.subject,
                        action_type=AuditActionType.CREATE if previous is None else AuditActionType.CHANGE,
                        record_type=BUDGET_ALLOCATION_RECORD_TYPE,
                        record_id=record_id,
                        previous_value=old_value,
                        new_value={**new_value, "authority_id": authority_id, "financial_year": year.label},
                    )
                )
                spend = Decimal(connection.execute(_SPEND_TOTAL, params).one().spend)
                if exceeds_alert_threshold(spend, request.amount):
                    self._raise_alert(
                        tx, connection, FinanceAlertKind.BUDGET_90_PERCENT_USED, authority_id, start_year,
                        spend, request.amount, None, now,
                    )
                saved = self._load_budget(connection, authority, start_year)
                assert saved is not None
        except _Unchanged as unchanged:
            assert unchanged.allocation is not None
            return unchanged.allocation
        self._deliver_quietly()
        return saved

    def budget_allocation(self, principal: Principal, authority_id: str, start_year: int) -> BudgetAllocation:
        """The stored Budget_Allocation (``budget_allocation:read``); :class:`BudgetAllocationNotFound` if none."""
        self._authorize(
            principal, Permission.BUDGET_ALLOCATION_READ, BUDGET_ALLOCATION_RECORD_TYPE, authority_id,
            f"{authority_id}:{start_year}",
        )
        with self._factory() as session:
            connection = session.connection()
            authority = self._authority(connection, authority_id)
            allocation = self._load_budget(connection, authority, start_year)
        if allocation is None:
            raise BudgetAllocationNotFound(f"{authority_id} has no Budget_Allocation for financial year {start_year}")
        return allocation

    @staticmethod
    def _load_budget(connection: Connection, authority: Any, start_year: int) -> BudgetAllocation | None:
        params = {"authority_id": authority.id, "year": start_year}
        row = connection.execute(_BUDGET, params).one_or_none()
        if row is None:
            return None
        splits = tuple(
            BudgetSplit(geographic_unit_id=s.geographic_unit_id, name=s.name, level=GeographicLevel(s.level), amount=s.amount)
            for s in connection.execute(_SPLITS, params)
        )
        return BudgetAllocation(
            authority_id=authority.id,
            financial_year=financial_year(start_year, authority.financial_year_start_month),
            amount=row.amount,
            splits=splits,
            recorded_at=to_sast(row.recorded_at),
            recorded_by=row.recorded_by,
            updated_at=to_sast(row.updated_at),
            updated_by=row.updated_by,
        )

    # -- Spend (12.4, 12.7-12.9) -----------------------------------------------------------------

    def on_work_order_closed(self, event: WorkOrderEvent) -> None:
        """Work_Order event handler; the closed Work_Order sweep retries a failure."""
        if not isinstance(event, WorkOrderClosed):
            return
        try:
            self.record_work_order(event.work_order_id)
        except Exception:
            logger.exception("Spend recording of closed Work_Order %s failed; the sweep will retry", event.work_order_id)

    def record_closed_work_orders(self, limit: int | None = None) -> SpendSweepResult:
        """Sweep: record the Spend of every closed Work_Order not recorded yet."""
        with self._factory() as session:
            ids = session.execute(_UNRECORDED, {"limit": limit or self._batch_size}).scalars().all()
        recorded = failed = 0
        for work_order_id in ids:
            try:
                if self.record_work_order(work_order_id, deliver=False) is not None:
                    recorded += 1
            except Exception:
                logger.exception("Spend recording of closed Work_Order %s failed", work_order_id)
                failed += 1
        self._deliver_quietly()
        return SpendSweepResult(recorded=recorded, failed=failed)

    def record_work_order(self, work_order_id: UUID, *, deliver: bool = True) -> SpendRecorded | None:
        """Record the Spend of a closed Work_Order (12.4) and raise any alert it causes (12.7, 12.8).

        Returns ``None`` when the Work_Order is unknown, not closed or already recorded.
        """
        try:
            with audited_transaction(self._factory, self.audit) as tx:
                connection = tx.session.connection()
                order = load_work_order(connection, work_order_id)
                if order is None or order.status is not WorkOrderStatus.CLOSED:
                    raise _Unchanged(None)
                authority = self._authority(connection, order.authority_id, lock=True)
                if connection.execute(_RECORDED, {"id": work_order_id}).first() is not None:
                    raise _Unchanged(None)
                result = self._record(tx, connection, order, authority, self.audit.clock.now())
        except _Unchanged:
            return None
        if deliver:
            self._deliver_quietly()
        return result

    def _record(self, tx: Any, connection: Connection, order: WorkOrder, authority: Any, now: datetime) -> SpendRecorded:
        assert order.closed_at is not None
        closed_at = to_sast(order.closed_at)
        year = financial_year_of(closed_at.date(), authority.financial_year_start_month)
        rows = connection.execute(_SPEND_SOURCE, {"id": order.work_order_id}).all()
        incomplete = [r.incident_id for r in rows if r.repair_cost is None or r.area_m2 is None]
        if not rows or incomplete:
            raise RuntimeError(f"closed Work_Order {order.work_order_id} lacks a repair cost or area for {incomplete}")
        lines = tuple(
            SpendLine(incident_id=r.incident_id, geographic_unit_id=r.unit_id, repair_cost=r.repair_cost, area_m2=r.area_m2)
            for r in rows
        )
        total = sum((line.repair_cost for line in lines), _ZERO)
        params = {"authority_id": order.authority_id, "year": year.start_year}
        connection.execute(
            _INSERT_FINANCE_ORDER,
            {
                **params,
                "id": order.work_order_id,
                "closed_at": order.closed_at,
                "total": total,
                "count": len(lines),
                "now": now,
            },
        )
        for line in lines:
            connection.execute(
                _INSERT_SPEND_LINE,
                {
                    **params,
                    "work_order_id": order.work_order_id,
                    "incident_id": line.incident_id,
                    "contractor_id": order.contractor_id,
                    "closed_at": order.closed_at,
                    "unit": line.geographic_unit_id,
                    "cost": line.repair_cost,
                    "area": line.area_m2,
                },
            )
        spend = Decimal(connection.execute(_SPEND_TOTAL, params).one().spend)
        budget_row = connection.execute(_BUDGET, params).one_or_none()
        budget = None if budget_row is None else budget_row.amount
        pct = percentage_used(spend, budget)
        tx.record(
            AuditRecord(
                actor=FINANCE_ACTOR,
                action_type=AuditActionType.CREATE,
                record_type=SPEND_RECORD_TYPE,
                record_id=str(order.work_order_id),
                new_value={
                    "authority_id": order.authority_id,
                    "financial_year": year.label,
                    "closed_at": closed_at,
                    "contractor_id": order.contractor_id,
                    "total_cost": total,
                    "lines": [line.model_dump(mode="json") for line in lines],
                    "authority_spend": spend,
                    "budget_allocation": budget,
                    "percentage_used": pct,
                },
            )
        )
        alerts: list[FinanceAlert] = []
        if budget is None:
            kind: FinanceAlertKind | None = FinanceAlertKind.NO_BUDGET_RECORDED
        elif exceeds_alert_threshold(spend, budget):
            kind = FinanceAlertKind.BUDGET_90_PERCENT_USED
        else:
            kind = None
        if kind is not None:
            alert = self._raise_alert(
                tx, connection, kind, order.authority_id, year.start_year, spend, budget, order.work_order_id, now
            )
            if alert is not None:
                alerts.append(alert)
        return SpendRecorded(
            work_order_id=order.work_order_id,
            authority_id=order.authority_id,
            financial_year=year,
            total_cost=total,
            lines=lines,
            spend=spend,
            budget_allocation=budget,
            percentage_used=pct,
            alerts=tuple(alerts),
        )

    def _raise_alert(
        self,
        tx: Any,
        connection: Connection,
        kind: FinanceAlertKind,
        authority_id: str,
        start_year: int,
        spend: Decimal,
        budget: Decimal | None,
        work_order_id: UUID | None,
        now: datetime,
    ) -> FinanceAlert | None:
        """Raise the alert unless it was raised before for the Authority and year; queue its notifications."""
        row = connection.execute(
            _INSERT_ALERT,
            {
                "kind": kind.value,
                "authority_id": authority_id,
                "year": start_year,
                "now": now,
                "spend": spend,
                "budget": budget,
                "pct": percentage_used(spend, budget),
                "work_order_id": work_order_id,
            },
        ).one_or_none()
        if row is None:
            return None
        for recipient in ALERT_RECIPIENTS:
            connection.execute(_INSERT_NOTIFICATION, {"alert_id": row.id, "recipient": recipient.value, "now": now})
        alert = _alert(row)
        tx.record(
            AuditRecord(
                actor=FINANCE_ACTOR,
                action_type=AuditActionType.CREATE,
                record_type=FINANCE_ALERT_RECORD_TYPE,
                record_id=str(alert.alert_id),
                new_value={**alert.model_dump(mode="json"), "notify": [r.value for r in ALERT_RECIPIENTS]},
            )
        )
        return alert

    # -- alert delivery (12.7, 12.8) -------------------------------------------------------------

    def deliver_notifications(self) -> DeliverySweepResult:
        """Hand each undelivered alert notification to the notifier; a refused one stays pending."""
        delivered = failed = 0
        while True:
            with self._factory() as session, session.begin():
                connection = session.connection()
                rows = connection.execute(_UNDELIVERED, {"limit": self._batch_size}).all()
                for row in rows:
                    notification = FinanceAlertNotification(
                        notification_id=row.notification_id,
                        alert_id=row.alert_id,
                        kind=FinanceAlertKind(row.kind),
                        recipient=FinanceAlertRecipient(row.recipient),
                        authority_id=row.authority_id,
                        authority_name=row.authority_name,
                        financial_year=financial_year(row.financial_year, row.financial_year_start_month),
                        spend=row.spend,
                        budget_allocation=row.budget_allocation,
                        percentage_used=row.percentage_used,
                        raised_at=to_sast(row.raised_at),
                        work_order_id=row.work_order_id,
                    )
                    try:
                        self.notifier.notify(notification)
                    except Exception as exc:
                        logger.warning("finance notification %s not delivered", row.notification_id, exc_info=True)
                        connection.execute(
                            _DELIVERY_FAILED, {"id": row.notification_id, "error": f"{type(exc).__name__}: {exc}"[:500]}
                        )
                        failed += 1
                        continue
                    connection.execute(_DELIVERED, {"id": row.notification_id, "now": self.audit.clock.now()})
                    delivered += 1
            # A failed row stays undelivered; stop rather than retry it in this run.
            if len(rows) < self._batch_size or failed:
                break
        return DeliverySweepResult(delivered=delivered, failed=failed)

    def _deliver_quietly(self) -> None:
        try:
            self.deliver_notifications()
        except Exception:
            logger.exception("finance notification delivery failed; the sweep will retry")

    # -- reports (12.5, 12.6, 12.8) --------------------------------------------------------------

    def summary(self, principal: Principal, authority_id: str, start_year: int | None = None) -> FinanceSummary:
        """Spend against budget of the Authority and its Geographic_Units (``spend:read``).

        ``start_year`` defaults to the financial year containing today (SAST).
        """
        label = "current" if start_year is None else str(start_year)
        for permission in (Permission.SPEND_READ, Permission.BUDGET_ALLOCATION_READ):
            self._authorize(principal, permission, SPEND_RECORD_TYPE, authority_id, f"{authority_id}:{label}")
        with self._factory() as session:
            connection = session.connection()
            authority = self._authority(connection, authority_id)
            month = authority.financial_year_start_month
            year = (
                financial_year_of(self.audit.clock.today(), month)
                if start_year is None
                else financial_year(start_year, month)
            )
            params = {"authority_id": authority_id, "year": year.start_year}
            totals = connection.execute(_SPEND_TOTAL, params).one()
            budget_row = connection.execute(_BUDGET, params).one_or_none()
            alerts = {FinanceAlertKind(r.kind): _alert(r) for r in connection.execute(_ALERTS, params)}
            unit_rows = connection.execute(_UNITS, {**params, "jurisdiction": authority.geographic_unit_id}).all()
        spend = Decimal(totals.spend)
        budget = None if budget_row is None else budget_row.amount
        units = sorted(
            (
                UnitFinance(
                    geographic_unit_id=r.id,
                    name=r.name,
                    level=GeographicLevel(r.level),
                    spend=Decimal(r.spend),
                    direct_spend=Decimal(r.direct_spend),
                    budget_allocation=r.budget,
                    percentage_used=percentage_used(Decimal(r.spend), r.budget),
                )
                for r in unit_rows
            ),
            key=lambda u: (_LEVEL_ORDER[u.level], u.geographic_unit_id),
        )
        alert = alerts.get(FinanceAlertKind.BUDGET_90_PERCENT_USED)
        return FinanceSummary(
            authority_id=authority_id,
            authority_name=authority.name,
            financial_year=year,
            budget_allocation=budget,
            spend=spend,
            percentage_used=percentage_used(spend, budget),
            no_budget_recorded=budget is None and totals.orders > 0,
            budget_alert_raised_at=None if alert is None else alert.raised_at,
            unlocated_spend=Decimal(totals.unlocated),
            closed_work_orders=totals.orders,
            units=tuple(units),
        )

    def cost_report(
        self,
        principal: Principal,
        start_year: int,
        *,
        group_by: CostGrouping = CostGrouping.AUTHORITY,
        authority_id: str | None = None,
    ) -> CostReport:
        """Cost per repair and per square metre for a financial year (``repair_cost:read``, 12.6).

        Without ``authority_id`` the report covers every Authority the caller may see. Each
        Authority's financial year is the one starting in ``start_year`` in its own start month.
        """
        resource = ResourceRef(COST_REPORT_RECORD_TYPE, authority_id or "all", ResourceScope(authority_id=authority_id))
        self._access.require(principal, Permission.REPAIR_COST_READ, resource)
        visible = principal.authority_filter(Permission.REPAIR_COST_READ)
        if authority_id is not None or not visible:
            self._access.authorize(principal, Permission.REPAIR_COST_READ, resource)
        params = {
            "year": start_year,
            "authority_id": authority_id,
            "all_authorities": visible is None,
            "authorities": sorted(visible or ()),
        }
        with self._factory() as session:
            rows = session.execute(_COSTS[group_by], params).all()
        report_rows = []
        for r in rows:
            totals = RepairTotals(spend=Decimal(r.spend), repairs=r.repairs, area_m2=Decimal(r.area_m2))
            report_rows.append(
                CostRow(
                    key=r.key,
                    name=r.name,
                    spend=totals.spend,
                    repairs=totals.repairs,
                    area_m2=totals.area_m2,
                    cost_per_repair=totals.cost_per_repair,
                    cost_per_m2=totals.cost_per_m2,
                )
            )
        return CostReport(group_by=group_by, financial_year=start_year, authority_id=authority_id, rows=tuple(report_rows))

    def no_budget_flags(self, principal: Principal, start_year: int | None = None) -> list[NoBudgetFlag]:
        """Authorities flagged "no budget recorded": Spend without a Budget_Allocation (12.8, ``spend:read``)."""
        resource = ResourceRef(SPEND_RECORD_TYPE, "no-budget")
        self._access.require(principal, Permission.SPEND_READ, resource)
        visible = principal.authority_filter(Permission.SPEND_READ)
        params = {"year": start_year, "all_authorities": visible is None, "authorities": sorted(visible or ())}
        with self._factory() as session:
            rows = session.execute(_NO_BUDGET, params).all()
        return [
            NoBudgetFlag(
                authority_id=r.authority_id,
                authority_name=r.name,
                financial_year=financial_year(r.financial_year, r.financial_year_start_month),
                spend=Decimal(r.spend),
                flagged_at=None if r.flagged_at is None else to_sast(r.flagged_at),
            )
            for r in rows
        ]


class _Unchanged(Exception):
    """Rolls back a transaction that found nothing to change."""

    def __init__(self, allocation: BudgetAllocation | None) -> None:
        super().__init__()
        self.allocation = allocation


__all__ = [
    "ALERT_RECIPIENTS",
    "BUDGET_ALLOCATION_RECORD_TYPE",
    "FINANCE_ACTOR",
    "FINANCE_ALERT_RECORD_TYPE",
    "SPEND_RECORD_TYPE",
    "AuthorityNotFound",
    "BudgetAllocation",
    "BudgetAllocationIn",
    "BudgetAllocationNotFound",
    "BudgetAllocationRejected",
    "BudgetSplit",
    "BudgetSplitIn",
    "CostGrouping",
    "CostReport",
    "CostRow",
    "DeliverySweepResult",
    "FieldError",
    "FinanceAlert",
    "FinanceAlertNotification",
    "FinanceNotifier",
    "FinanceService",
    "FinanceSummary",
    "InMemoryFinanceNotifier",
    "NoBudgetFlag",
    "SpendLine",
    "SpendRecorded",
    "SpendSweepResult",
    "UnitFinance",
    "budget_errors",
    "parse_budget_allocation",
]
