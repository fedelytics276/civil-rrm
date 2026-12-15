"""USSD, WhatsApp and call-centre adapters (Requirements 4.5, 4.11, 4.14)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_reporting import ChannelAdapters, ReportingService
from roadfix_reporting.api import create_channel_router
from roadfix_reporting.channels import (
    CALL_CENTRE_LOCATION_REQUIRED,
    LOCATION_REQUIRED_REPLY,
    USSD_DESCRIBE,
    USSD_LOCATION_REQUIRED_REPLY,
    USSD_MENU,
)
from roadfix_reporting.reference import REFERENCE_PATTERN

GATEWAY_TOKEN = "gateway-secret"
LOCATION = {"latitude": -26.2041, "longitude": 28.0473}


@pytest.fixture
def client(service: ReportingService) -> Iterator[TestClient]:
    def gateway(x_gateway_token: str | None = Header(None)) -> None:
        if x_gateway_token != GATEWAY_TOKEN:
            raise HTTPException(status_code=401, detail="unknown gateway")

    app = FastAPI()
    app.include_router(create_channel_router(ChannelAdapters(service), require_channel_gateway=gateway))
    with TestClient(app, headers={"x-gateway-token": GATEWAY_TOKEN}) as test_client:
        yield test_client


def reports(factory: sessionmaker[Session]) -> list[Any]:
    with factory() as session:
        return session.execute(
            text(
                "SELECT reference_number, channel, location_source, description, channel_contact, captured_by"
                " FROM report ORDER BY received_at, reference_number"
            )
        ).all()


def actor_of(factory: sessionmaker[Session], reference: str) -> str:
    with factory() as session:
        return session.execute(
            text("SELECT actor FROM audit_log WHERE record_type = 'report' AND new_value->>'reference_number' = :ref"),
            {"ref": reference},
        ).scalar_one()


def ussd(client: TestClient, text_input: str, location: dict[str, float] | None = LOCATION) -> str:
    body: dict[str, Any] = {"session_id": "ussd-1", "phone_number": "+27820000001", "text": text_input}
    if location is not None:
        body["location"] = location
    response = client.post("/channels/ussd", json=body)
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/plain")
    return response.text


def test_ussd_report_returns_the_reference_on_the_session(client: TestClient, factory: sessionmaker[Session]):
    assert ussd(client, "") == USSD_MENU
    assert ussd(client, "1") == USSD_DESCRIBE
    assert ussd(client, "1", location=None) == USSD_LOCATION_REQUIRED_REPLY
    assert ussd(client, "1*Big hole near the taxi rank", location=None) == USSD_LOCATION_REQUIRED_REPLY
    assert reports(factory) == []

    reply = ussd(client, "1*Big hole near the taxi rank")
    assert reply.startswith("END Thank you.")
    [row] = reports(factory)
    assert row.reference_number in reply and REFERENCE_PATTERN.match(row.reference_number)
    assert (row.channel, row.location_source, row.description, row.channel_contact) == (
        "USSD", "shared through channel", "Big hole near the taxi rank", "+27820000001",
    )
    # The gateway redelivers the final step: same reference, no second Report.
    assert ussd(client, "1*Big hole near the taxi rank") == reply
    assert len(reports(factory)) == 1


def test_whatsapp_requires_a_shared_location_and_replies_to_the_sender(client: TestClient, factory: sessionmaker[Session]):
    message = {"message_id": "wamid.1", "wa_id": "27820000002", "text": "Pothole outside no. 12"}
    missing = client.post("/channels/whatsapp/messages", json=message).json()
    assert missing["accepted"] is False and missing["to"] == "27820000002"
    assert missing["message"] == LOCATION_REQUIRED_REPLY and missing["reference_number"] is None
    assert reports(factory) == []

    reply = client.post("/channels/whatsapp/messages", json={**message, "message_id": "wamid.2", "location": LOCATION}).json()
    assert reply["accepted"] is True and reply["to"] == "27820000002"
    assert reply["reference_number"] in reply["message"]
    [row] = reports(factory)
    assert (row.channel, row.location_source, row.channel_contact) == ("WhatsApp", "shared through channel", "27820000002")
    assert actor_of(factory, row.reference_number) == "reporting_service"

    too_long = client.post(
        "/channels/whatsapp/messages", json={**message, "message_id": "wamid.3", "location": LOCATION, "text": "x" * 501}
    ).json()
    assert too_long["accepted"] is False and too_long["errors"][0]["field"] == "description"


def test_call_centre_report_needs_the_operators_location(client: TestClient, factory: sessionmaker[Session]):
    capture = {"capture_id": "call-9-1", "agent_id": "agent-7", "caller_number": "+27110000000", "description": "Two potholes"}
    missing = client.post("/channels/call-centre/reports", json=capture).json()
    assert (missing["accepted"], missing["message"]) == (False, CALL_CENTRE_LOCATION_REQUIRED)
    assert missing["errors"] == [{"field": "location", "message": CALL_CENTRE_LOCATION_REQUIRED}]
    assert reports(factory) == []

    saved = client.post("/channels/call-centre/reports", json={**capture, "location": LOCATION}).json()
    assert saved["accepted"] is True
    [row] = reports(factory)
    assert (row.reference_number, row.channel, row.location_source, row.captured_by) == (
        saved["reference_number"], "call centre", "captured by operator", "agent-7",
    )
    assert actor_of(factory, row.reference_number) == "call_centre:agent-7"


def test_channel_endpoints_require_the_gateway(client: TestClient):
    body = {"session_id": "s", "phone_number": "+27820000001", "text": ""}
    assert client.post("/channels/ussd", json=body, headers={"x-gateway-token": "wrong"}).status_code == 401
