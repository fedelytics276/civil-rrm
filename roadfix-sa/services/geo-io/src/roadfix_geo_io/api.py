"""``POST /geo/import`` and ``GET /geo/export``: GeoJSON exchange for Platform_Administrators (Requirement 7).

* ``POST /geo/import``: the request body is the GeoJSON file (``application/geo+json`` or
  ``application/json``). A declared ``Content-Length`` over 200 MB is refused before the body
  is read, and reading stops as soon as the body passes 200 MB (413). A rejected file returns
  422 with the failing features (first 1,000 plus the total), hierarchy violations or
  ownership violations, and nothing is changed. An applied import returns the added, changed
  and unchanged counts for Road_Segments and boundaries.
* ``GET /geo/export?kind=road_segments|boundaries``: the nation by default, or one
  ``geographic_unit_id`` or one ``authority_id``; 404 when the selected record does not exist.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from starlette.concurrency import run_in_threadpool

from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal
from roadfix_geo_io.geojson import (
    ExportKind,
    ExportScope,
    ExportScopeNotFound,
    GeoFeaturesRejected,
    GeoFileInvalid,
    GeoImportRejected,
    GeoLimitExceeded,
    check_file_size,
)
from roadfix_geo_io.hierarchy import HierarchyLoadRejected
from roadfix_geo_io.importer import GeoExchangeService, GeoImportResult
from roadfix_geo_io.ownership import OwnershipChangeRejected

GEOJSON_MEDIA_TYPE = "application/geo+json"
IMPORT_REJECTED_MESSAGE = "The GeoJSON file was rejected; no records were changed."
_UNPROCESSABLE = 422  # Unprocessable Content; the starlette constant name varies by version
_CONTENT_TOO_LARGE = 413


def _rejection(exc: Exception) -> HTTPException:
    """The HTTP error for a rejected import; every body names what failed."""
    detail: dict[str, Any] = {"message": IMPORT_REJECTED_MESSAGE, "reason": str(exc)}
    code = _UNPROCESSABLE
    if isinstance(exc, GeoLimitExceeded):
        code = _CONTENT_TOO_LARGE
        detail.update(error="limit_exceeded", limit=exc.limit.value, maximum=exc.maximum, actual=exc.actual)
    elif isinstance(exc, GeoFileInvalid):
        detail.update(error="invalid_file")
    elif isinstance(exc, GeoFeaturesRejected):
        detail.update(
            error="invalid_features",
            total_failing_features=exc.total_failing_features,
            failures=[f.model_dump(mode="json") for f in exc.failures],
        )
    elif isinstance(exc, HierarchyLoadRejected):
        detail.update(
            error="hierarchy_rejected",
            failing_unit_ids=exc.failing_unit_ids,
            violations=[v.model_dump(mode="json") for v in exc.violations],
        )
    elif isinstance(exc, OwnershipChangeRejected):
        detail.update(error="ownership_rejected", violations=[v.model_dump(mode="json") for v in exc.violations])
    return HTTPException(status_code=code, detail=detail)


async def _read_body(request: Request) -> bytes:
    """The request body, refused as soon as it is known to be over 200 MB."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit():
        check_file_size(int(declared))
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        check_file_size(size)
        chunks.append(chunk)
    return b"".join(chunks)


def create_geo_router(
    service: GeoExchangeService,
    *,
    current_principal: Callable[..., Principal],
) -> APIRouter:
    """Router for ``/geo/import`` and ``/geo/export``.

    ``current_principal`` is the authentication dependency (normally
    :meth:`~roadfix_common.auth.Authenticator.current_principal`); the service authorises each
    call with ``road_ownership_map:manage`` (Platform_Administrator).
    """
    router = APIRouter(prefix="/geo", tags=["geo"])

    @router.post(
        "/import",
        response_model=GeoImportResult,
        summary="Import Road_Segments and Geographic_Unit boundaries from GeoJSON",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {GEOJSON_MEDIA_TYPE: {"schema": {"type": "object"}}, "application/json": {"schema": {"type": "object"}}},
            }
        },
    )
    async def import_geojson(request: Request, principal: Principal = Depends(current_principal)) -> GeoImportResult:
        # Authorise before reading up to 200 MB of body.
        await run_in_threadpool(service.authorize, principal, "import")
        try:
            content = await _read_body(request)
            return await run_in_threadpool(service.import_geojson, principal, content)
        except (GeoImportRejected, HierarchyLoadRejected, OwnershipChangeRejected) as exc:
            raise _rejection(exc) from exc
        except AuditWriteError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    @router.get(
        "/export",
        response_class=Response,
        summary="Export Road_Segments or Geographic_Unit boundaries as GeoJSON",
        responses={200: {"content": {GEOJSON_MEDIA_TYPE: {}}}},
    )
    def export_geojson(
        kind: ExportKind = Query(..., description="road_segments or boundaries"),
        geographic_unit_id: str | None = Query(None, min_length=1, max_length=100),
        authority_id: str | None = Query(None, min_length=1, max_length=100),
        principal: Principal = Depends(current_principal),
    ) -> Response:
        if geographic_unit_id is not None and authority_id is not None:
            raise HTTPException(
                status_code=_UNPROCESSABLE,
                detail="select the nation, one geographic_unit_id or one authority_id, not both",
            )
        scope = ExportScope(geographic_unit_id=geographic_unit_id, authority_id=authority_id)
        try:
            content = service.export_geojson(principal, kind, scope)
        except ExportScopeNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return Response(
            content=content,
            media_type=GEOJSON_MEDIA_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{kind.value}.geojson"'},
        )

    return router
