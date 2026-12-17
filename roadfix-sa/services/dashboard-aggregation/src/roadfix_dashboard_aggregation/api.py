"""Campaign_Dashboard metrics endpoints (Requirements 3.1-3.12, 3.14-3.17, 8.6) and the
Authority_Dashboard endpoints (:func:`create_authority_dashboard_router`, Requirements 15.1-15.6).

Served by the dashboard aggregation service from its read tables (design: Campaign_Dashboard
"metrics served by the Python dashboard aggregation service"). Every endpoint needs
``campaign_dashboard:read``; an own-Authority grant limits units below Province level to the
user's jurisdiction (3.15). Filters, all optional and combined with AND (3.12):
``authority`` and ``severity`` (repeatable), ``reported_from`` / ``reported_to`` (SAST dates,
inclusive) and ``road_class`` (1-5, repeatable).

* ``GET /campaigns/{campaign_id}/metrics?unit=``: the Campaign_Metrics of ``unit`` (default the
  national node), its children grouped for drill-down, the path back to the national node,
  targets with variance or "no target", map bands with the legend, the unlocated count
  (national view only) and the last-updated time.
* ``GET /campaigns/{campaign_id}/metrics/export?unit=``: the same as CSV, one row per displayed
  unit the user may view (3.16).
* ``GET /campaigns/{campaign_id}/metrics/sla-breaches?unit=&limit=``: the SLA breach list (8.6).

403 outside the role permissions; 404 for an unknown Campaign or Geographic_Unit; 409 for a
scheduled Campaign; 422 for invalid filters; 503 when the metrics are unavailable, so the
dashboard keeps the previous selection on screen and offers a retry (3.17).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from pydantic import ValidationError
from roadfix_common.auth import Principal
from roadfix_common.domain import Severity

from roadfix_dashboard_aggregation.authority_dashboard import (
    DEFAULT_LIST_LIMIT,
    MAX_FINANCIAL_YEAR,
    MAX_LIST_LIMIT,
    MIN_FINANCIAL_YEAR,
    AuthorityDashboardService,
    AuthorityDashboardView,
    AuthorityNotFound,
    AuthorityOption,
)
from roadfix_dashboard_aggregation.drilldown import CampaignMetricsView, MetricsFilters, SlaBreach
from roadfix_dashboard_aggregation.metrics_service import (
    DEFAULT_BREACH_LIMIT,
    MAX_BREACH_LIMIT,
    CampaignMetricsService,
    CampaignNotFound,
    CampaignNotStarted,
    GeographicUnitNotFound,
    MetricsUnavailable,
)

_UNPROCESSABLE = 422
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"


def metrics_filters(
    authority: list[str] = Query(default=[], description="Authority identifier; repeat for several"),
    severity: list[Severity] = Query(default=[], description="Severity; repeat for several"),
    reported_from: date | None = Query(default=None, description="First SAST reporting date, inclusive"),
    reported_to: date | None = Query(default=None, description="Last SAST reporting date, inclusive"),
    road_class: list[int] = Query(default=[], description="Functional road class 1 to 5; repeat for several"),
) -> MetricsFilters:
    """The filters of a request; 422 when they are invalid."""
    try:
        return MetricsFilters(
            authorities=tuple(dict.fromkeys(authority)),
            severities=tuple(dict.fromkeys(severity)),
            reported_from=reported_from,
            reported_to=reported_to,
            road_classes=tuple(dict.fromkeys(road_class)),
        )
    except ValidationError as exc:
        errors = [{"field": ".".join(str(p) for p in e["loc"]) or "filters", "message": e["msg"]} for e in exc.errors()]
        raise HTTPException(status_code=_UNPROCESSABLE, detail={"errors": errors}) from exc


def _call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except (CampaignNotFound, GeographicUnitNotFound) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except CampaignNotStarted as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except MetricsUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


def create_metrics_router(
    service: CampaignMetricsService, *, current_principal: Callable[..., Principal]
) -> APIRouter:
    """Metrics endpoints. ``current_principal`` is the FastAPI dependency returning the :class:`Principal`."""
    router = APIRouter(tags=["campaign dashboard"])

    @router.get(
        "/campaigns/{campaign_id}/metrics",
        response_model=CampaignMetricsView,
        summary="Campaign_Metrics of a Geographic_Unit and its children",
    )
    def campaign_metrics(
        campaign_id: UUID,
        unit: str | None = Query(default=None, description="Geographic_Unit id; default the national node"),
        filters: MetricsFilters = Depends(metrics_filters),
        principal: Principal = Depends(current_principal),
    ) -> CampaignMetricsView:
        return _call(lambda: service.metrics(principal, campaign_id, unit, filters))

    @router.get(
        "/campaigns/{campaign_id}/metrics/export",
        response_class=Response,
        responses={200: {"content": {"text/csv": {}}}},
        summary="The displayed Campaign_Metrics as CSV",
    )
    def export_metrics(
        campaign_id: UUID,
        unit: str | None = Query(default=None),
        filters: MetricsFilters = Depends(metrics_filters),
        principal: Principal = Depends(current_principal),
    ) -> Response:
        body = _call(lambda: service.export_csv(principal, campaign_id, unit, filters))
        # The unit id was found in the hierarchy, but keep the header safe whatever it holds.
        safe_unit = "".join(c if (c.isascii() and c.isalnum()) or c in "-_" else "_" for c in (unit or "national"))
        name = f"campaign-{campaign_id}-{safe_unit}-metrics.csv"
        return Response(
            content=body,
            media_type=CSV_MEDIA_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @router.get(
        "/campaigns/{campaign_id}/metrics/sla-breaches",
        response_model=list[SlaBreach],
        summary="SLA breach list of a Geographic_Unit, most overdue first",
    )
    def sla_breaches(
        campaign_id: UUID,
        unit: str | None = Query(default=None),
        limit: int = Query(default=DEFAULT_BREACH_LIMIT, ge=1, le=MAX_BREACH_LIMIT),
        filters: MetricsFilters = Depends(metrics_filters),
        principal: Principal = Depends(current_principal),
    ) -> list[SlaBreach]:
        return _call(lambda: service.sla_breaches(principal, campaign_id, unit, filters, limit))

    return router


def create_authority_dashboard_router(
    service: AuthorityDashboardService, *, current_principal: Callable[..., Principal]
) -> APIRouter:
    """Authority_Dashboard endpoints (Requirements 8.6, 11.6, 15.1-15.6).

    * ``GET /authority-dashboard/authorities``: the Authorities whose dashboard the caller may
      open (its own Authority, or every Authority with a national view).
    * ``GET /authorities/{authority_id}/dashboard?financial_year=&limit=``: the dashboard for one
      financial year (start year; default the Authority's current one). ``limit`` caps the SLA
      breach and inspection-overdue lists; their full counts are always returned.

    403 (with no content, recorded in the Audit_Log) for an Authority outside the caller's
    ``authority_dashboard:read`` scope (15.5); 404 for an unknown Authority the caller may see.
    """
    router = APIRouter(tags=["authority dashboard"])

    @router.get(
        "/authority-dashboard/authorities",
        response_model=list[AuthorityOption],
        summary="Authorities whose Authority_Dashboard the caller may open",
    )
    def dashboard_authorities(principal: Principal = Depends(current_principal)) -> list[AuthorityOption]:
        return service.authorities(principal)

    @router.get(
        "/authorities/{authority_id}/dashboard",
        response_model=AuthorityDashboardView,
        summary="Authority_Dashboard of one Authority for a financial year",
    )
    def authority_dashboard(
        authority_id: str = Path(min_length=1, max_length=100),
        financial_year: int | None = Query(
            default=None,
            ge=MIN_FINANCIAL_YEAR,
            le=MAX_FINANCIAL_YEAR,
            description="Calendar year the financial year starts in; default the current financial year",
        ),
        limit: int = Query(default=DEFAULT_LIST_LIMIT, ge=1, le=MAX_LIST_LIMIT),
        principal: Principal = Depends(current_principal),
    ) -> AuthorityDashboardView:
        try:
            return service.dashboard(principal, authority_id, financial_year, limit)
        except AuthorityNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return router


__all__ = ["CSV_MEDIA_TYPE", "create_authority_dashboard_router", "create_metrics_router", "metrics_filters"]
