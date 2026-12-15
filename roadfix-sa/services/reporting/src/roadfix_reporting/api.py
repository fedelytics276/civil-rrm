"""Reporting_Service HTTP endpoints (Requirements 4.1-4.3, 4.5-4.7, 4.11, 4.12, 4.14).

Reporter endpoints (open to anonymous reporters; a bearer token, if sent, links the Report to
the registered reporter):

* ``POST /reports``: one mobile app or lite web app Report. 201 with the reference number; 200
  with the same reference when the device's ``client_report_id`` was already received; 422 with
  every failing field when the Report is rejected (no reference number is issued).
* ``POST /reports/batch``: the device's stored offline Reports, in submission order. 200 with one
  result per Report, in the same order.
* ``GET /reports/{reference_number}``: the Report's status; its own details only for the linked
  registered reporter.

Channel gateway endpoints (``require_channel_gateway`` authenticates the gateway's service
account and is mandatory):

* ``POST /channels/ussd``: the next USSD screen as ``text/plain`` (``CON``/``END``).
* ``POST /channels/whatsapp/messages``: the reply to send to the sender.
* ``POST /channels/call-centre/reports``: the reference number for the operator to read out, or
  the missing-location message.

A Report whose Audit_Log entry cannot be written is not created (503).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from roadfix_common.audit import AuditWriteError
from roadfix_common.auth import Principal
from roadfix_common.domain import IncidentStatus
from roadfix_reporting.channels import (
    CallCentreReport,
    ChannelAdapters,
    ChannelReply,
    UssdRequest,
    WhatsAppMessage,
    WhatsAppReply,
)
from roadfix_reporting.service import BatchItemResult, ReportingService, ReportNotFound, ReportStatus
from roadfix_reporting.validation import REPORT_REJECTED_MESSAGE, AppReportIn, ReportFieldError, ReportRejected

MAX_REPORT_BODY_BYTES = 8 * 1024 * 1024
MAX_BATCH_BODY_BYTES = 32 * 1024 * 1024
_UNPROCESSABLE = 422  # Unprocessable Content; the starlette constant name varies by version
_CONTENT_TOO_LARGE = 413


class ReportReceiptOut(BaseModel):
    reference_number: str
    status: IncidentStatus = IncidentStatus.RECEIVED
    received_at: datetime
    already_received: bool = False


class BatchItemOut(BaseModel):
    index: int
    client_report_id: str | None
    outcome: str
    reference_number: str | None = None
    received_at: datetime | None = None
    errors: list[dict[str, str]] = []

    @classmethod
    def of(cls, result: BatchItemResult) -> BatchItemOut:
        return cls(
            index=result.index,
            client_report_id=result.client_report_id,
            outcome=result.outcome.value,
            reference_number=result.reference_number,
            received_at=result.received_at,
            errors=[e.as_dict() for e in result.errors],
        )


class BatchOut(BaseModel):
    results: list[BatchItemOut]


def _rejected(errors: tuple[ReportFieldError, ...] | list[ReportFieldError]) -> HTTPException:
    return HTTPException(
        status_code=_UNPROCESSABLE,
        detail={"message": REPORT_REJECTED_MESSAGE, "errors": [e.as_dict() for e in errors]},
    )


def _too_large(limit: int) -> HTTPException:
    return HTTPException(status_code=_CONTENT_TOO_LARGE, detail=f"The request is larger than {limit} bytes.")


async def _read_json(request: Request, limit: int) -> Any:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise _too_large(limit)
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise _too_large(limit)
        chunks.append(chunk)
    try:
        return json.loads(b"".join(chunks))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _rejected([ReportFieldError("body", "The request body is not valid JSON.")]) from exc


def _unavailable(exc: AuditWriteError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


def create_reporting_router(
    service: ReportingService,
    *,
    optional_principal: Callable[..., Principal | None],
) -> APIRouter:
    """``optional_principal`` is normally :meth:`~roadfix_common.auth.Authenticator.optional_principal`."""
    router = APIRouter(tags=["reports"])

    @router.post(
        "/reports",
        response_model=ReportReceiptOut,
        status_code=status.HTTP_201_CREATED,
        summary="Submit a Report from the mobile app or lite web app",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": {"type": "object", "title": AppReportIn.__name__}}},
            }
        },
    )
    async def submit_report(
        request: Request, response: Response, principal: Principal | None = Depends(optional_principal)
    ) -> ReportReceiptOut:
        payload = await _read_json(request, MAX_REPORT_BODY_BYTES)
        try:
            receipt = await run_in_threadpool(service.submit_app_report, principal, payload)
        except ReportRejected as exc:
            raise _rejected(exc.errors) from exc
        except AuditWriteError as exc:
            raise _unavailable(exc) from exc
        if not receipt.created:
            response.status_code = status.HTTP_200_OK
        return ReportReceiptOut(
            reference_number=receipt.reference_number, received_at=receipt.received_at, already_received=not receipt.created
        )

    @router.post(
        "/reports/batch",
        response_model=BatchOut,
        summary="Upload the Reports stored on a device while offline, in submission order",
    )
    async def submit_batch(request: Request, principal: Principal | None = Depends(optional_principal)) -> BatchOut:
        payload = await _read_json(request, MAX_BATCH_BODY_BYTES)
        try:
            results = await run_in_threadpool(service.submit_batch, principal, payload)
        except ReportRejected as exc:
            raise _rejected(exc.errors) from exc
        except AuditWriteError as exc:
            raise _unavailable(exc) from exc
        return BatchOut(results=[BatchItemOut.of(r) for r in results])

    @router.get("/reports/{reference_number}", response_model=ReportStatus, summary="Status of a Report")
    def report_status(reference_number: str, principal: Principal | None = Depends(optional_principal)) -> ReportStatus:
        try:
            return service.report_status(principal, reference_number)
        except ReportNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return router


def create_channel_router(
    adapters: ChannelAdapters,
    *,
    require_channel_gateway: Callable[..., Any],
) -> APIRouter:
    """Router for the channel gateways; ``require_channel_gateway`` must authenticate the caller."""
    router = APIRouter(prefix="/channels", tags=["report channels"], dependencies=[Depends(require_channel_gateway)])

    @router.post("/ussd", response_class=PlainTextResponse, summary="Next USSD screen")
    def ussd(body: UssdRequest) -> PlainTextResponse:
        try:
            return PlainTextResponse(adapters.ussd(body))
        except AuditWriteError as exc:
            raise _unavailable(exc) from exc

    @router.post("/whatsapp/messages", response_model=WhatsAppReply, summary="Report from a WhatsApp message")
    def whatsapp(body: WhatsAppMessage) -> WhatsAppReply:
        try:
            return adapters.whatsapp(body)
        except AuditWriteError as exc:
            raise _unavailable(exc) from exc

    @router.post("/call-centre/reports", response_model=ChannelReply, summary="Report captured by the call centre")
    def call_centre(body: CallCentreReport) -> ChannelReply:
        try:
            return adapters.call_centre(body)
        except AuditWriteError as exc:
            raise _unavailable(exc) from exc

    return router
