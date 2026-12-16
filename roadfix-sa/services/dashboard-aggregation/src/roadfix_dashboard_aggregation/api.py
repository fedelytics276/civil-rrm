"""Campaign_Dashboard metrics endpoints (Requirements 3.1-3.12, 3.14-3.17, 8.6).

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

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import ValidationError
from roadfix_common.auth import Principal
from roadfix_common.domain import Severity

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


__all__ = ["CSV_MEDIA_TYPE", "create_metrics_router", "metrics_filters"]
