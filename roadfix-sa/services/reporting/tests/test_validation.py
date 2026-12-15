"""Report validation, photo EXIF inspection, reference numbers and hand-off tiers (no database).

Requirements 4.1, 4.2, 4.3, 4.10, 19.3-19.5.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

from roadfix_common.clock import SAST
from roadfix_common.domain import ReportChannel
from roadfix_reporting import (
    PhotoMetadataError,
    ReportRejected,
    inspect_photo,
    new_reference_number,
    normalise_reference,
    tier_for,
    validate_app_report,
)
from roadfix_reporting.reference import REFERENCE_PATTERN


def fields(exc: pytest.ExceptionInfo[ReportRejected]) -> dict[str, str]:
    return {e.field: e.message for e in exc.value.errors}


def test_valid_app_report_carries_location_photos_and_channel(make_report: Callable[..., dict[str, Any]]):
    report = validate_app_report(make_report(channel="lite web app", description="x" * 500))
    assert report.channel is ReportChannel.LITE_WEB_APP
    assert (report.location.longitude, report.location.latitude) == (28.0473, -26.2041)
    assert len(report.description or "") == 500
    [photo] = report.photos
    assert photo.metadata.captured_at == datetime(2026, 6, 1, 8, 55, tzinfo=SAST)
    assert photo.metadata.latitude == pytest.approx(-26.2041, abs=1e-6)
    assert photo.metadata.longitude == pytest.approx(28.0473, abs=1e-6)


def test_every_failing_field_is_reported_together(make_report: Callable[..., dict[str, Any]]):
    with pytest.raises(ReportRejected) as missing:
        validate_app_report(make_report(location=None, photos=[], description="x" * 501))
    assert fields(missing) == {
        "location": "A GPS location is required.",
        "photos": "At least 1 photo is required.",
        "description": "The description can be at most 500 characters; it has 501.",
    }


def test_photo_rules(make_report: Callable[..., dict[str, Any]], make_photo: Callable[..., dict[str, str]]):
    with pytest.raises(ReportRejected) as too_many:
        validate_app_report(make_report(photos=[make_photo()] * 6))
    assert fields(too_many) == {"photos": "At most 5 photos can be attached; 6 were attached."}

    photos = [
        make_photo(),
        make_photo(gps=None),
        make_photo(taken=None, offset=None),
        {"data": "aGVsbG8="},  # "hello": not a JPEG
        {"data": "not base64!"},
    ]
    with pytest.raises(ReportRejected) as bad:
        validate_app_report(make_report(photos=photos))
    errors = fields(bad)
    assert set(errors) == {"photos[1]", "photos[2]", "photos[3]", "photos[4]"}
    assert "no embedded GPS location" in errors["photos[1]"]
    assert "no embedded capture timestamp" in errors["photos[2]"]
    assert "not a JPEG" in errors["photos[3]"]
    assert "base64" in errors["photos[4]"]


def test_capture_time_falls_back_to_gps_utc_then_sast(make_jpeg: Callable[..., bytes]):
    gps_time = inspect_photo(make_jpeg(offset=None, gps_utc=("2026:06:01", (6.0, 30.0, 0.0))))
    assert gps_time.captured_at == datetime(2026, 6, 1, 8, 30, tzinfo=SAST)
    local = inspect_photo(make_jpeg(offset=None))
    assert local.captured_at == datetime(2026, 6, 1, 8, 55, tzinfo=SAST)
    with pytest.raises(PhotoMetadataError):
        inspect_photo(make_jpeg(taken="not a date", offset=None))


def test_batch_items_require_device_id_and_submission_time(make_report: Callable[..., dict[str, Any]]):
    with pytest.raises(ReportRejected) as exc:
        validate_app_report(make_report(), batch_item=True)
    assert set(fields(exc)) == {"client_report_id", "submitted_at"}


def test_reference_numbers_are_readable_and_normalised():
    reference = new_reference_number()
    assert REFERENCE_PATTERN.match(reference)
    assert normalise_reference(reference.lower().replace("-", " ")) == reference
    assert normalise_reference("rf-0o1il-abcde") == "RF-00111-ABCDE"
    assert normalise_reference("RF-123") is None


@pytest.mark.parametrize(
    ("position", "tier", "deadline"),
    [
        (1, 1, timedelta(minutes=5)),
        (50_000, 1, timedelta(minutes=5)),
        (50_001, 2, timedelta(minutes=60)),
        (250_000, 2, timedelta(minutes=60)),
        (250_001, 3, timedelta(hours=24)),
    ],
)
def test_handoff_tier_by_position_in_the_day(position: int, tier: int, deadline: timedelta):
    assert (tier_for(position).number, tier_for(position).deadline) == (tier, deadline)
