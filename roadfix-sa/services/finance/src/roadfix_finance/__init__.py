"""Finance_Module (Requirements 12.1-12.9).

* :mod:`~roadfix_finance.rules`: pure rules: financial years (April or July start), Rand amount
  ranges, percentage used, cost per repair and per square metre, and the exact 90% threshold.
* :mod:`~roadfix_finance.service`: Budget_Allocations and their Geographic_Unit splits, Spend
  recorded from closed Work_Orders (event plus idempotent sweep), spend-against-budget and
  cost-per-repair reports, and the one-time 90% and "no budget recorded" alerts with their
  delivery outbox.
* :mod:`~roadfix_finance.api` and :mod:`~roadfix_finance.tasks`: endpoints and Celery Beat timers.

The database side is Alembic revision ``0015`` in ``db/migrations``.
"""

from roadfix_finance.api import create_finance_router
from roadfix_finance.rules import (
    FinancialYear,
    RepairTotals,
    default_start_month,
    exceeds_alert_threshold,
    financial_year,
    financial_year_of,
    is_budget_amount,
    per_unit,
    percentage_used,
    repair_totals,
)
from roadfix_finance.service import (
    FINANCE_ACTOR,
    AuthorityNotFound,
    BudgetAllocation,
    BudgetAllocationIn,
    BudgetAllocationNotFound,
    BudgetAllocationRejected,
    BudgetSplit,
    BudgetSplitIn,
    CostGrouping,
    CostReport,
    CostRow,
    FinanceAlert,
    FinanceAlertNotification,
    FinanceNotifier,
    FinanceService,
    FinanceSummary,
    InMemoryFinanceNotifier,
    NoBudgetFlag,
    SpendLine,
    SpendRecorded,
    UnitFinance,
    budget_errors,
    parse_budget_allocation,
)

__all__ = [
    "FINANCE_ACTOR",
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
    "FinanceAlert",
    "FinanceAlertNotification",
    "FinanceNotifier",
    "FinanceService",
    "FinanceSummary",
    "FinancialYear",
    "InMemoryFinanceNotifier",
    "NoBudgetFlag",
    "RepairTotals",
    "SpendLine",
    "SpendRecorded",
    "UnitFinance",
    "budget_errors",
    "create_finance_router",
    "default_start_month",
    "exceeds_alert_threshold",
    "financial_year",
    "financial_year_of",
    "is_budget_amount",
    "parse_budget_allocation",
    "per_unit",
    "percentage_used",
    "repair_totals",
]
