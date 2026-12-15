"""In-app Report photos: embedded GPS and capture time, and object storage (Requirements 4.1, 4.3, 4.10).

:func:`inspect_photo` reads the EXIF block of a JPEG taken by the in-app camera, which embeds
the device GPS location (GPS IFD) and the capture timestamp (``DateTimeOriginal``, with
``OffsetTimeOriginal`` when present). Only the metadata is parsed; pixels are never decoded.

:class:`PhotoStore` is the object-storage port. Keys are flat strings and objects are written
once, which maps directly onto an S3/MinIO bucket (``put_object``/``get_object``/
``delete_object``). :class:`InMemoryPhotoStore` and :class:`LocalPhotoStore` are the test and
single-node implementations.
"""

from __future__ import annotations

import hashlib
import io
import math
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, UnidentifiedImageError
from PIL.ExifTags import GPS, IFD, Base

from roadfix_common.clock import SAST

JPEG_CONTENT_TYPE = "image/jpeg"
_EXIF_DATETIME = "%Y:%m:%d %H:%M:%S"


class PhotoMetadataError(ValueError):
    """The photo is not an in-app camera JPEG with embedded GPS location and capture timestamp."""


@dataclass(frozen=True, slots=True)
class PhotoMetadata:
    longitude: float
    latitude: float
    captured_at: datetime


@dataclass(frozen=True, slots=True)
class CapturedPhoto:
    """A validated photo ready to store."""

    content: bytes
    content_type: str
    metadata: PhotoMetadata

    @property
    def sha256(self) -> bytes:
        return hashlib.sha256(self.content).digest()


# --- EXIF ---------------------------------------------------------------------------------------


def _coordinate(dms: Any, ref: Any, *, positive: str, negative: str, limit: float) -> float | None:
    """Decimal degrees from an EXIF degrees/minutes/seconds triple and its hemisphere reference."""
    if dms is None or ref is None:
        return None
    try:
        degrees, minutes, seconds = (float(part) for part in dms)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    hemisphere = ref.decode("ascii", "replace") if isinstance(ref, bytes) else str(ref)
    hemisphere = hemisphere.strip("\x00 ").upper()
    if hemisphere not in (positive, negative):
        return None
    if not all(math.isfinite(v) and v >= 0 for v in (degrees, minutes, seconds)) or minutes >= 60 or seconds >= 60:
        return None
    value = degrees + minutes / 60 + seconds / 3600
    if value > limit:
        return None
    return -value if hemisphere == negative else value


def _offset(raw: Any) -> timezone | None:
    """``OffsetTimeOriginal`` such as ``+02:00``."""
    if not isinstance(raw, str):
        return None
    text = raw.strip("\x00 ")
    if len(text) != 6 or text[0] not in "+-" or text[3] != ":":
        return None
    try:
        hours, minutes = int(text[1:3]), int(text[4:6])
    except ValueError:
        return None
    if hours > 14 or minutes >= 60:
        return None
    delta = timedelta(hours=hours, minutes=minutes)
    return timezone(-delta if text[0] == "-" else delta)


def _gps_timestamp(gps: Any) -> datetime | None:
    """GPS date and time stamp, which EXIF defines in UTC."""
    date_stamp, time_stamp = gps.get(GPS.GPSDateStamp), gps.get(GPS.GPSTimeStamp)
    if not isinstance(date_stamp, str) or time_stamp is None:
        return None
    try:
        hours, minutes, seconds = (float(part) for part in time_stamp)
        day = datetime.strptime(date_stamp.strip("\x00 "), "%Y:%m:%d").replace(tzinfo=timezone.utc)
        return day + timedelta(hours=hours, minutes=minutes, seconds=seconds)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None


def _capture_time(exif_ifd: Any, gps: Any) -> datetime | None:
    """Capture time: ``DateTimeOriginal`` with its offset, else the GPS UTC stamp, else
    ``DateTimeOriginal`` read as SAST (devices in South Africa without an offset tag)."""
    original = exif_ifd.get(Base.DateTimeOriginal)
    local: datetime | None = None
    if isinstance(original, str):
        try:
            local = datetime.strptime(original.strip("\x00 "), _EXIF_DATETIME)
        except ValueError:
            local = None
    offset = _offset(exif_ifd.get(Base.OffsetTimeOriginal))
    if local is not None and offset is not None:
        return local.replace(tzinfo=offset).astimezone(SAST)
    from_gps = _gps_timestamp(gps)
    if from_gps is not None:
        return from_gps.astimezone(SAST)
    if local is not None:
        return local.replace(tzinfo=SAST)
    return None


def inspect_photo(content: bytes) -> PhotoMetadata:
    """The embedded GPS location and capture time of an in-app camera JPEG.

    Raises :class:`PhotoMetadataError` naming what is missing.
    """
    try:
        with Image.open(io.BytesIO(content), formats=["JPEG"]) as image:
            exif = image.getexif()
            gps = exif.get_ifd(IFD.GPSInfo)
            exif_ifd = exif.get_ifd(IFD.Exif)
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise PhotoMetadataError("The photo is not a JPEG image taken with the in-app camera.") from exc

    latitude = _coordinate(gps.get(GPS.GPSLatitude), gps.get(GPS.GPSLatitudeRef), positive="N", negative="S", limit=90)
    longitude = _coordinate(
        gps.get(GPS.GPSLongitude), gps.get(GPS.GPSLongitudeRef), positive="E", negative="W", limit=180
    )
    captured_at = _capture_time(exif_ifd, gps)
    missing = []
    if latitude is None or longitude is None:
        missing.append("GPS location")
    if captured_at is None:
        missing.append("capture timestamp")
    if missing:
        raise PhotoMetadataError(
            f"The photo has no embedded {' or '.join(missing)}. Take the photo with the in-app camera "
            "with location turned on."
        )
    assert latitude is not None and longitude is not None and captured_at is not None
    return PhotoMetadata(longitude=longitude, latitude=latitude, captured_at=captured_at)


# --- Object storage -----------------------------------------------------------------------------


class PhotoStore(Protocol):
    """Write-once object storage for photo bytes (an S3/MinIO bucket in production)."""

    def put(self, key: str, content: bytes, content_type: str) -> None: ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None:
        """Remove ``key``; a missing key is not an error."""
        ...


def photo_key(report_id: object, position: int) -> str:
    return f"reports/{report_id}/{position}.jpg"


class InMemoryPhotoStore:
    """Photo store held in process memory, for tests."""

    def __init__(self) -> None:
        self._objects: dict[str, tuple[bytes, str]] = {}
        self._lock = threading.Lock()

    def put(self, key: str, content: bytes, content_type: str) -> None:
        with self._lock:
            self._objects[key] = (bytes(content), content_type)

    def get(self, key: str) -> bytes:
        with self._lock:
            return self._objects[key][0]

    def delete(self, key: str) -> None:
        with self._lock:
            self._objects.pop(key, None)

    def keys(self) -> list[str]:
        with self._lock:
            return sorted(self._objects)


class LocalPhotoStore:
    """Photo store in a local directory. Keys map to relative paths below ``root``."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root) or path == self.root:
            raise ValueError(f"photo key {key!r} is outside the store")
        return path

    def put(self, key: str, content: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".partial")
        partial.write_bytes(content)
        partial.replace(path)  # atomic within one filesystem

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
