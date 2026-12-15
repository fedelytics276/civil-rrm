"""Shared fixtures for the Reporting_Service tests.

``make_jpeg`` builds small JPEGs like the in-app camera's, with EXIF GPS and capture time.
Database fixtures run on the shared PostGIS ``db_connection`` (rolled back after each test).
"""

from __future__ import annotations

import base64
import io
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest
from PIL import Image
from PIL.ExifTags import GPS, Base
from sqlalchemy import Connection
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth import AccessControl
from roadfix_common.clock import SAST, ManualClock
from roadfix_reporting import InMemoryPhotoStore, ReportingService

START = datetime(2026, 6, 1, 9, 0, 0, tzinfo=SAST)
JHB = (28.0473, -26.2041)  # (longitude, latitude)


def _dms(value: float) -> tuple[float, float, float]:
    value = abs(value)
    degrees = int(value)
    minutes = int((value - degrees) * 60)
    seconds = round((value - degrees - minutes / 60) * 3600, 4)
    return float(degrees), float(minutes), seconds


def jpeg(
    *,
    gps: tuple[float, float] | None = JHB,
    taken: str | None = "2026:06:01 08:55:00",
    offset: str | None = "+02:00",
    gps_utc: tuple[str, tuple[float, float, float]] | None = None,
) -> bytes:
    exif = Image.Exif()
    gps_ifd: dict[int, Any] = {}
    if gps is not None:
        longitude, latitude = gps
        gps_ifd.update(
            {
                GPS.GPSLatitudeRef: "S" if latitude < 0 else "N",
                GPS.GPSLatitude: _dms(latitude),
                GPS.GPSLongitudeRef: "W" if longitude < 0 else "E",
                GPS.GPSLongitude: _dms(longitude),
            }
        )
    if gps_utc is not None:
        gps_ifd.update({GPS.GPSDateStamp: gps_utc[0], GPS.GPSTimeStamp: gps_utc[1]})
    if gps_ifd:
        exif[Base.GPSInfo] = gps_ifd
    exif_ifd: dict[int, Any] = {}
    if taken is not None:
        exif_ifd[Base.DateTimeOriginal] = taken
    if offset is not None:
        exif_ifd[Base.OffsetTimeOriginal] = offset
    if exif_ifd:
        exif[Base.ExifOffset] = exif_ifd
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), (90, 90, 90)).save(buffer, "JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def photo(**kwargs: Any) -> dict[str, str]:
    return {"content_type": "image/jpeg", "data": base64.b64encode(jpeg(**kwargs)).decode("ascii")}


def app_report(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "channel": "mobile app",
        "location": {"latitude": JHB[1], "longitude": JHB[0]},
        "description": "Deep pothole in the left lane",
        "photos": [photo()],
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


@pytest.fixture
def make_jpeg() -> Callable[..., bytes]:
    return jpeg


@pytest.fixture
def make_photo() -> Callable[..., dict[str, str]]:
    return photo


@pytest.fixture
def make_report() -> Callable[..., dict[str, Any]]:
    return app_report


@pytest.fixture
def factory(db_connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def audit(clock: ManualClock) -> AuditLog:
    return AuditLog(clock)


@pytest.fixture
def photo_store() -> InMemoryPhotoStore:
    return InMemoryPhotoStore()


@pytest.fixture
def service(factory: sessionmaker[Session], audit: AuditLog, photo_store: InMemoryPhotoStore) -> ReportingService:
    return ReportingService(factory, audit, AccessControl(factory, audit), photo_store)
