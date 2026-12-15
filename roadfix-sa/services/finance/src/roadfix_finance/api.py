"""Finance_Module endpoints (Requirements 12.1-12.3, 12.5, 12.6, 12.8).

* ``PUT /authorities/{authority_id}/budget-allocations/{financial_year}`` with ``{"amount": "1000000.00",
  "splits": [{"geographic_unit_id": ..., "amount": ...}]}``: record the Budget_Allocation of the
  Roads_Manager's Authority for the financial year starting in ``financial_year``
  (``budget_allocation:record``). 422 with ``errors`` naming each failing value (12.3).
* ``GET /authorities/{authority_id}/budget-allocations/{financial_year}``: the stored
  Budget_Allocation and split (``budget_allocation:read``); 404 when none.
* ``GET /authorities/{authority_id}/finance?financial_year=``: Spend, Budget_Allocation and Spend
  as a percentage of it for the Authority and each Geographic_Unit (``spend:read``); the
  current financial year when ``financial_year`` is left out (12.5, 12.8).
* ``GET /finance/cost-per-repair?financial_year=&group_by=&authority_id=``: cost per repair and
  per square metre per Authority, Contractor or Geographic_Unit (``repair_cost:read``, 12.6).
* ``GET /finance/no-budget?financial_year=``: Authorities flagged "no budget recorded" (12.8).

Outside the caller's permissions or Authority every endpoint answers 403 with the fixed message;
404 for an unknown Authority; 503 when the Audit_Log entry cannot be written (nothing changed).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, status
from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal

from roadfix_finance.service import (
    AuthorityNotFound,
    BudgetAllocation,
    BudgetAllocationNotFound,
    BudgetAllocationRejected,
    CostGrouping,
    CostReport,
    FinanceService,
    FinanceSummary,
    NoBudgetFlag,
)

_UNPROCESSABLE = 422


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except BudgetAllocationRejected as exc:
        raise HTTPException(
            status_code=_UNPROCESSABLE, detail={"errors": [e.model_dump(mode="json") for e in exc.errors]}
        ) from exc
    except (AuthorityNotFound, BudgetAllocationNotFound) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=_UNPROCESSABLE, detail=str(exc)) from exc
    except AuditWriteError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_finance_router(service: FinanceService, *, current_principal: Callable[..., Principal]) -> APIRouter:
    """Finance endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`."""
    router = APIRouter(tags=["finance"])

    @router.put(
        "/authorities/{authority_id}/budget-allocations/{financial_year}",
        response_model=BudgetAllocation,
        summary="Record the Budget_Allocation of an Authority for a financial year",
    )
    def record_budget_allocation(
        authority_id: str,
        financial_year: int,
        payload: Any = Body(...),
        principal: Principal = Depends(current_principal),
    ) -> BudgetAllocation:
        return _call(lambda: service.record_budget_allocation(principal, authority_id, financial_year, payload))

    @router.get(
        "/authorities/{authority_id}/budget-allocations/{financial_year}",
        response_model=BudgetAllocation,
        summary="The Budget_Allocation of an Authority for a financial year",
    )
    def budget_allocation(
        authority_id: str, financial_year: int, principal: Principal = Depends(current_principal)
    ) -> BudgetAllocation:
        return _call(lambda: service.budget_allocation(principal, authority_id, financial_year))

    @router.get(
        "/authorities/{authority_id}/finance",
        response_model=FinanceSummary,
        summary="Spend against budget of an Authority and its Geographic_Units",
    )
    def summary(
        authority_id: str, financial_year: int | None = None, principal: Principal = Depends(current_principal)
    ) -> FinanceSummary:
        return _call(lambda: service.summary(principal, authority_id, financial_year))

    @router.get("/finance/cost-per-repair", response_model=CostReport, summary="Cost per repair and per square metre")
    def cost_report(
        financial_year: int,
        group_by: CostGrouping = CostGrouping.AUTHORITY,
        authority_id: str | None = None,
        principal: Principal = Depends(current_principal),
    ) -> CostReport:
        return _call(
            lambda: service.cost_report(principal, financial_year, group_by=group_by, authority_id=authority_id)
        )

    @router.get(
        "/finance/no-budget", response_model=list[NoBudgetFlag], summary='Authorities with "no budget recorded"'
    )
    def no_budget(
        financial_year: int | None = None, principal: Principal = Depends(current_principal)
    ) -> list[NoBudgetFlag]:
        return _call(lambda: service.no_budget_flags(principal, financial_year))

    return router


__all__ = ["create_finance_router"]
