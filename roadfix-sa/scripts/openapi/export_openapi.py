"""Export the OpenAPI document of every RoadFix SA FastAPI service.

Usage (from the monorepo root)::

    uv run python scripts/openapi/export_openapi.py --out packages/api-client/openapi

Each service is assembled here from its router factories, the same routers a deployment
mounts. Route registration never calls the injected services, so they are replaced by an
``_Unwired`` placeholder that raises if anything tries to use it. Authentication uses the real
:class:`~roadfix_common.auth.Authenticator` dependencies so the documents carry the Keycloak
bearer security scheme.

The output is deterministic (stable key order, two-space indent, trailing newline) so that CI
can regenerate it and fail when the committed client has drifted from the services.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, FastAPI

from roadfix_common.auth import (
    Authenticator,
    create_role_admin_router,
    create_session_router,
    create_sign_in_router,
)
from roadfix_common.audit.api import create_audit_router
from roadfix_common.config.api import create_config_router


class _Unwired:
    """Stands in for a service object; OpenAPI export must never call it."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attribute: str) -> Any:
        raise RuntimeError(f"{self._name}.{attribute} used during OpenAPI export")


def _unwired(name: str) -> Any:
    return _Unwired(name)


# Only the bound dependency methods are used; their bodies never run during export.
_auth = Authenticator(
    verifier=_unwired("verifier"),
    resolver=_unwired("resolver"),
    sign_in=_unwired("sign_in"),
    access=_unwired("access"),
)
_current = _auth.current_principal
_optional = _auth.optional_principal


def _no_engine() -> Any:
    raise RuntimeError("database engine used during OpenAPI export")


@dataclass(frozen=True)
class ServiceSpec:
    """One FastAPI service: its file name, title, Python distribution and routers."""

    name: str
    title: str
    distribution: str
    routers: Callable[[], Iterable[APIRouter]]


def _common() -> list[APIRouter]:
    return [
        create_session_router(current_principal=_current),
        create_sign_in_router(_unwired("SignInGuard"), require_identity_provider=_current),
        create_audit_router(get_engine=_no_engine, require_auditor=_current),
        create_config_router(_unwired("AuthorityConfigService"), current_principal=_current),
        create_role_admin_router(_unwired("RoleAdministration"), current_principal=_current),
    ]


def _reporting() -> list[APIRouter]:
    from roadfix_reporting.api import create_channel_router, create_reporting_router

    return [
        create_reporting_router(_unwired("ReportingService"), optional_principal=_optional),
        create_channel_router(_unwired("ChannelAdapters"), require_channel_gateway=_current),
    ]


def _dedup() -> list[APIRouter]:
    from roadfix_dedup import create_triage_router

    return [create_triage_router(_unwired("TriageService"), current_principal=_current)]


def _geo_io() -> list[APIRouter]:
    from roadfix_geo_io.api import create_geo_router
    from roadfix_geo_io.assignment.api import create_assignment_router

    return [
        create_geo_router(_unwired("GeoExchangeService"), current_principal=_current),
        create_assignment_router(_unwired("GeographicAssignmentService"), current_principal=_current),
    ]


def _routing() -> list[APIRouter]:
    from roadfix_routing import create_dispute_router, create_routing_router

    return [
        create_routing_router(_unwired("RoutingService"), current_principal=_current),
        create_dispute_router(_unwired("DisputeService"), current_principal=_current),
    ]


def _escalation() -> list[APIRouter]:
    from roadfix_escalation import create_escalation_router

    return [create_escalation_router(_unwired("EscalationService"), current_principal=_current)]


def _risk() -> list[APIRouter]:
    from roadfix_risk.api import create_planning_router

    return [create_planning_router(_unwired("PlanningService"), current_principal=_current)]


def _work_orders() -> list[APIRouter]:
    from roadfix_work_orders.api import create_work_order_router

    return [
        create_work_order_router(
            _unwired("WorkOrderService"),
            current_principal=_current,
            closing=_unwired("WorkOrderClosingService"),
        )
    ]


def _qa() -> list[APIRouter]:
    from roadfix_qa import create_qa_router

    return [create_qa_router(_unwired("QAService"), _unwired("WarrantyService"), current_principal=_current)]


def _finance() -> list[APIRouter]:
    from roadfix_finance import create_finance_router

    return [create_finance_router(_unwired("FinanceService"), current_principal=_current)]


def _campaigns() -> list[APIRouter]:
    from roadfix_campaigns import create_campaign_router

    return [create_campaign_router(_unwired("CampaignService"), current_principal=_current)]


def _dashboard_aggregation() -> list[APIRouter]:
    from roadfix_dashboard_aggregation import create_authority_dashboard_router, create_metrics_router

    return [
        create_metrics_router(_unwired("CampaignMetricsService"), current_principal=_current),
        create_authority_dashboard_router(_unwired("AuthorityDashboardService"), current_principal=_current),
    ]


SERVICES: tuple[ServiceSpec, ...] = (
    ServiceSpec("common", "RoadFix SA platform (auth, audit, configuration)", "roadfix-common", _common),
    ServiceSpec("reporting", "RoadFix SA Reporting_Service", "roadfix-reporting", _reporting),
    ServiceSpec("dedup", "RoadFix SA Dedup_Service and triage", "roadfix-dedup", _dedup),
    ServiceSpec("geo-io", "RoadFix SA Geo_Parser, Geo_Printer and geographic assignment", "roadfix-geo-io", _geo_io),
    ServiceSpec("routing", "RoadFix SA Routing_Engine and ownership disputes", "roadfix-routing", _routing),
    ServiceSpec("escalation", "RoadFix SA Escalation_Service", "roadfix-escalation", _escalation),
    ServiceSpec("risk", "RoadFix SA Risk_Engine planning", "roadfix-risk", _risk),
    ServiceSpec("work-orders", "RoadFix SA Work_Order_Service", "roadfix-work-orders", _work_orders),
    ServiceSpec("qa", "RoadFix SA QA_Service", "roadfix-qa", _qa),
    ServiceSpec("finance", "RoadFix SA Finance_Module", "roadfix-finance", _finance),
    ServiceSpec("campaigns", "RoadFix SA Campaign_Manager", "roadfix-campaigns", _campaigns),
    ServiceSpec(
        "dashboard-aggregation",
        "RoadFix SA Campaign_Dashboard and Authority_Dashboard metrics",
        "roadfix-dashboard-aggregation",
        _dashboard_aggregation,
    ),
)


def build_app(spec: ServiceSpec) -> FastAPI:
    app = FastAPI(title=spec.title, version=version(spec.distribution))
    for router in spec.routers():
        app.include_router(router)
    return app


def openapi_document(spec: ServiceSpec) -> dict[str, Any]:
    return cast(dict[str, Any], build_app(spec).openapi())


def render(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def export(out_dir: Path, names: Iterable[str] | None = None) -> list[Path]:
    wanted = set(names) if names else None
    unknown = (wanted or set()) - {spec.name for spec in SERVICES}
    if unknown:
        raise SystemExit(f"unknown service(s): {', '.join(sorted(unknown))}")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for spec in SERVICES:
        if wanted is not None and spec.name not in wanted:
            continue
        path = out_dir / f"{spec.name}.json"
        path.write_text(render(openapi_document(spec)), encoding="utf-8")
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="directory for <service>.json files")
    parser.add_argument("services", nargs="*", help="limit to these services (default: all)")
    args = parser.parse_args(argv)
    for path in export(args.out, args.services):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
