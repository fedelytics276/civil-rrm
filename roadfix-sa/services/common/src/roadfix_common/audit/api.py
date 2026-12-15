"""``GET /audit/integrity``: the Auditor's hash-chain integrity check (Requirement 16.3)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import Engine

from roadfix_common.audit.log import IntegrityReport, check_integrity


def create_audit_router(
    *,
    get_engine: Callable[..., Engine],
    require_auditor: Callable[..., Any],
) -> APIRouter:
    """Router exposing ``GET /audit/integrity``.

    ``get_engine`` is a FastAPI dependency returning the database engine. ``require_auditor``
    is the dependency that authorises the caller as an Auditor and rejects anyone else; it is
    required so the endpoint is never mounted without access control.
    """
    router = APIRouter(prefix="/audit", tags=["audit"])

    @router.get(
        "/integrity",
        response_model=IntegrityReport,
        summary="Check the Audit_Log hash chain",
        dependencies=[Depends(require_auditor)],
    )
    def audit_integrity(engine: Engine = Depends(get_engine)) -> IntegrityReport:
        """Report whether the chain is intact, the entries checked and the first broken entry."""
        with engine.connect().execution_options(
            isolation_level="REPEATABLE READ", postgresql_readonly=True
        ) as connection, connection.begin():
            return check_integrity(connection)

    return router
