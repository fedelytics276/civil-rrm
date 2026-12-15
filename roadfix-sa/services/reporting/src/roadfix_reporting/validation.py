"""Validation of submitted Reports, with one error per failing field (Requirements 4.1-4.3, 4.10, 4.14).

:func:`validate_app_report` checks a mobile app or lite web app Report: GPS location, 1 to 5
in-app JPEG photos each with embedded GPS location and capture timestamp, and a description of
at most 500 characters. Every failing field is reported together in :class:`ReportRejected`,
so the app can mark all of them while the reporter's data stays on the device (4.3).

Field paths use dots and indexes, for example ``location.latitude`` or ``photos[2]``.
"""

from __future__ import annotations

import base64
import binascii
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator, model_validator
from pydantic_core import PydanticCustomError

from roadfix_common.clock import to_sast
from roadfix_common.domain import ReportChannel
from roadfix_reporting.photos import JPEG_CONTENT_TYPE, CapturedPhoto, PhotoMetadataError, inspect_photo

MIN_PHOTOS = 1
MAX_PHOTOS = 5
MAX_DESCRIPTION_LENGTH = 500
MAX_PHOTO_BYTES = 1024 * 1024
"""Safety limit per decoded photo. Apps compress a whole Report to 500 KB or less (4.9)."""

REPORT_REJECTED_MESSAGE = "The Report was not created. Correct the fields listed and submit again."
LOCATION_REQUIRED = "A GPS location is required."
PHOTO_REQUIRED = "At least 1 photo is required."
TOO_MANY_PHOTOS = "At most 5 photos can be attached; {count} were attached."
DESCRIPTION_TOO_LONG = "The description can be at most 500 characters; it has {length}."


@dataclass(frozen=True, slots=True)
class ReportFieldError:
    field: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"field": self.field, "message": self.message}


class ReportRejected(ValueError):
    """The Report was not created; ``errors`` names each failing field (4.3)."""

    def __init__(self, errors: list[ReportFieldError] | tuple[ReportFieldError, ...]) -> None:
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in self.errors))


def _field_error(message: str, **context: Any) -> PydanticCustomError:
    return PydanticCustomError("report_field", message, context or None)


def field_path(loc: tuple[int | str, ...]) -> str:
    path = ""
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else str(part)
    return path or "body"


def errors_of(exc: ValidationError, prefix: tuple[int | str, ...] = ()) -> list[ReportFieldError]:
    return [ReportFieldError(field_path(prefix + tuple(e["loc"])), e["msg"]) for e in exc.errors()]


# --- Models -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GeoPoint:
    longitude: float
    latitude: float


class LocationIn(BaseModel):
    """A WGS84 GPS location."""

    model_config = ConfigDict(extra="forbid")

    latitude: float = Field(allow_inf_nan=False)
    longitude: float = Field(allow_inf_nan=False)

    @field_validator("latitude")
    @classmethod
    def _latitude(cls, value: float) -> float:
        if not -90 <= value <= 90:
            raise _field_error("Latitude must be between -90 and 90 degrees.")
        return value

    @field_validator("longitude")
    @classmethod
    def _longitude(cls, value: float) -> float:
        if not -180 <= value <= 180:
            raise _field_error("Longitude must be between -180 and 180 degrees.")
        return value

    def point(self) -> GeoPoint:
        return GeoPoint(longitude=self.longitude, latitude=self.latitude)


class PhotoIn(BaseModel):
    """A photo from the in-app camera, base64-encoded JPEG."""

    model_config = ConfigDict(extra="forbid")

    content_type: Literal["image/jpeg"] = JPEG_CONTENT_TYPE
    data: str = Field(description="Base64-encoded JPEG with EXIF GPS location and capture timestamp")

    _photo: CapturedPhoto | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _inspect(self) -> PhotoIn:
        try:
            content = base64.b64decode(self.data, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise _field_error("The photo data is not valid base64.") from exc
        if not content:
            raise _field_error("The photo is empty.")
        if len(content) > MAX_PHOTO_BYTES:
            raise _field_error("The photo is larger than {limit} bytes.", limit=MAX_PHOTO_BYTES)
        try:
            metadata = inspect_photo(content)
        except PhotoMetadataError as exc:
            raise _field_error(str(exc)) from exc
        self._photo = CapturedPhoto(content=content, content_type=self.content_type, metadata=metadata)
        return self

    @property
    def photo(self) -> CapturedPhoto:
        assert self._photo is not None
        return self._photo


def _description(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > MAX_DESCRIPTION_LENGTH:
        raise _field_error(DESCRIPTION_TOO_LONG, length=len(value))
    return value or None


class AppReportIn(BaseModel):
    """``POST /reports`` body: a mobile app or lite web app Report."""

    model_config = ConfigDict(extra="forbid")

    channel: Literal["mobile app", "lite web app"] = Field(description="Submission channel (4.11)")
    client_report_id: UUID | None = Field(
        None, description="The device's id for this Report; a retried upload returns the Report already created"
    )
    location: LocationIn | None = Field(None, validate_default=True)
    description: str | None = None
    photos: list[PhotoIn] = Field(default_factory=list, validate_default=True)
    submitted_at: AwareDatetime | None = Field(None, description="When the reporter submitted it on the device")

    @field_validator("location")
    @classmethod
    def _location_required(cls, value: LocationIn | None) -> LocationIn:
        if value is None:
            raise _field_error(LOCATION_REQUIRED)
        return value

    @field_validator("photos", mode="before")
    @classmethod
    def _photo_count(cls, value: Any) -> Any:
        if isinstance(value, list):
            if len(value) < MIN_PHOTOS:
                raise _field_error(PHOTO_REQUIRED)
            if len(value) > MAX_PHOTOS:
                raise _field_error(TOO_MANY_PHOTOS, count=len(value))
        return value

    @field_validator("description")
    @classmethod
    def _description_length(cls, value: str | None) -> str | None:
        return _description(value)


class BatchReportIn(AppReportIn):
    """One stored Report in an offline flush; the device id and submission time are required."""

    client_report_id: UUID  # type: ignore[assignment]
    submitted_at: AwareDatetime  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class ValidatedAppReport:
    channel: ReportChannel
    location: GeoPoint
    description: str | None
    photos: tuple[CapturedPhoto, ...]
    client_report_id: UUID | None
    submitted_at: datetime | None


def _validated(model: AppReportIn) -> ValidatedAppReport:
    assert model.location is not None
    return ValidatedAppReport(
        channel=ReportChannel(model.channel),
        location=model.location.point(),
        description=model.description,
        photos=tuple(p.photo for p in model.photos),
        client_report_id=model.client_report_id,
        submitted_at=to_sast(model.submitted_at) if model.submitted_at is not None else None,
    )


def validate_app_report(payload: Any, *, batch_item: bool = False) -> ValidatedAppReport:
    """Validate a mobile app or lite web app Report, or raise :class:`ReportRejected`."""
    if not isinstance(payload, Mapping):
        raise ReportRejected([ReportFieldError("body", "The Report must be a JSON object.")])
    model_type = BatchReportIn if batch_item else AppReportIn
    try:
        model = model_type.model_validate(payload)
    except ValidationError as exc:
        raise ReportRejected(errors_of(exc)) from exc
    return _validated(model)


def check_description(value: str | None) -> str | None:
    """Description rule shared by every channel (4.2); raises :class:`ReportRejected`."""
    try:
        return _description(value)
    except PydanticCustomError as exc:
        raise ReportRejected([ReportFieldError("description", exc.message())]) from exc


def check_location(latitude: float, longitude: float) -> GeoPoint:
    """A WGS84 location from a channel, or :class:`ReportRejected`."""
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        raise ReportRejected([ReportFieldError("location", "The location is not a valid GPS position.")])
    try:
        return LocationIn(latitude=latitude, longitude=longitude).point()
    except ValidationError as exc:
        raise ReportRejected(errors_of(exc, ("location",))) from exc
