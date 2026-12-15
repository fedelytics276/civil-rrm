"""USSD, WhatsApp and call-centre adapters (Requirements 4.5, 4.11, 4.14).

Each adapter turns what its channel gateway sends into a :class:`~roadfix_reporting.service.NewReport`
with the channel recorded, and returns the reply the gateway delivers on the same channel: the
reference number, or a message that a location is required (no Report is created without one).

* **USSD** (stateless gateway session; ``text`` is the reporter's inputs joined by ``*``). The
  location is the one the gateway shares for the session (network cell location). Replies use
  the gateway convention ``CON`` (menu continues) and ``END`` (session ends).
* **WhatsApp**: an inbound message normalised by the WhatsApp gateway, with the location the
  reporter shared and any text as the description.
* **Call centre**: the call-centre system, with the location the operator captured.

The gateway's session, message or capture id is the idempotency key, so a redelivered webhook returns the
same reference instead of creating a second Report.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from roadfix_common.domain import ReportChannel, ReportLocationSource
from roadfix_reporting.service import REPORTING_ACTOR, NewReport, ReportingService
from roadfix_reporting.validation import (
    LocationIn,
    ReportFieldError,
    ReportRejected,
    check_description,
    check_location,
)

LOCATION_REQUIRED_REPLY = "A location is required to report a pothole. Share the pothole's location and try again."
USSD_LOCATION_REQUIRED_REPLY = (
    "END A location is required to report a pothole, and your network did not share one. "
    "Please report on WhatsApp or call the toll-free number."
)
USSD_MENU = "CON RoadFix SA: report a pothole\n1. Report a pothole where I am now"
USSD_DESCRIBE = "CON Describe the pothole (optional), or reply 0 to skip."
USSD_INVALID = "END Invalid choice. Dial again to report a pothole."
CALL_CENTRE_LOCATION_REQUIRED = "A location is required: capture the pothole's location before saving the Report."


def confirmation(reference_number: str) -> str:
    return f"Thank you. Your pothole Report reference number is {reference_number}."


class ChannelReply(BaseModel):
    """What the gateway sends back to the reporter on the same channel."""

    accepted: bool
    reference_number: str | None = None
    message: str
    errors: list[dict[str, str]] = Field(default_factory=list)


class UssdRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1, max_length=255)
    phone_number: str = Field(min_length=1, max_length=32)
    service_code: str | None = Field(None, max_length=32)
    text: str = Field("", max_length=1000)
    location: LocationIn | None = Field(None, description="Location the network shares for the session")


class WhatsAppMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1, max_length=255)
    wa_id: str = Field(min_length=1, max_length=32, description="Sender's WhatsApp id; the reply goes here")
    location: LocationIn | None = Field(None, description="Location the reporter shared")
    text: str | None = Field(None, description="Description of the pothole")


class WhatsAppReply(ChannelReply):
    to: str


class CallCentreReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capture_id: str = Field(
        min_length=1, max_length=255, description="Call-centre system id of this capture; one call may capture several"
    )
    agent_id: str = Field(min_length=1, max_length=200)
    caller_number: str | None = Field(None, min_length=1, max_length=32)
    location: LocationIn | None = Field(None, description="Location the operator captured")
    description: str | None = None


def _errors(exc: ReportRejected) -> list[dict[str, str]]:
    return [e.as_dict() for e in exc.errors]


class ChannelAdapters:
    def __init__(self, service: ReportingService) -> None:
        self._service = service

    def _create(
        self,
        channel: ReportChannel,
        location: LocationIn,
        source: ReportLocationSource,
        *,
        key: str,
        description: str | None,
        contact: str | None,
        captured_by: str | None = None,
        actor: str = REPORTING_ACTOR,
    ) -> ChannelReply:
        try:
            point = check_location(location.latitude, location.longitude)
            text = check_description(description.strip() if description else None)
        except ReportRejected as exc:
            return ChannelReply(accepted=False, message=exc.errors[0].message, errors=_errors(exc))
        receipt = self._service.create(
            NewReport(
                channel=channel,
                location=point,
                location_source=source,
                actor=actor,
                description=text,
                idempotency_key=key,
                channel_contact=contact,
                captured_by=captured_by,
            )
        )
        return ChannelReply(
            accepted=True, reference_number=receipt.reference_number, message=confirmation(receipt.reference_number)
        )

    def ussd(self, request: UssdRequest) -> str:
        """The next USSD screen."""
        inputs = request.text.split("*") if request.text else []
        if not inputs:
            return USSD_MENU
        if inputs[0] != "1":
            return USSD_INVALID
        if request.location is None:
            return USSD_LOCATION_REQUIRED_REPLY
        if len(inputs) == 1:
            return USSD_DESCRIBE
        description = "*".join(inputs[1:]).strip()
        reply = self._create(
            ReportChannel.USSD,
            request.location,
            ReportLocationSource.SHARED_THROUGH_CHANNEL,
            key=request.session_id,
            description=None if description == "0" else description,
            contact=request.phone_number,
        )
        return f"END {reply.message}"

    def whatsapp(self, message: WhatsAppMessage) -> WhatsAppReply:
        if message.location is None:
            return WhatsAppReply(
                to=message.wa_id,
                accepted=False,
                message=LOCATION_REQUIRED_REPLY,
                errors=[ReportFieldError("location", LOCATION_REQUIRED_REPLY).as_dict()],
            )
        reply = self._create(
            ReportChannel.WHATSAPP,
            message.location,
            ReportLocationSource.SHARED_THROUGH_CHANNEL,
            key=message.message_id,
            description=message.text,
            contact=message.wa_id,
        )
        return WhatsAppReply(to=message.wa_id, **reply.model_dump())

    def call_centre(self, report: CallCentreReport) -> ChannelReply:
        if report.location is None:
            return ChannelReply(
                accepted=False,
                message=CALL_CENTRE_LOCATION_REQUIRED,
                errors=[ReportFieldError("location", CALL_CENTRE_LOCATION_REQUIRED).as_dict()],
            )
        return self._create(
            ReportChannel.CALL_CENTRE,
            report.location,
            ReportLocationSource.CAPTURED_BY_OPERATOR,
            key=report.capture_id,
            description=report.description,
            contact=report.caller_number,
            captured_by=report.agent_id,
            actor=f"call_centre:{report.agent_id}",
        )
