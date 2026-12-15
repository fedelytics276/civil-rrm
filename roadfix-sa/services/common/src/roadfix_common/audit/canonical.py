"""Canonical form and SHA-256 chaining of Audit_Log entries (Requirement 16.2).

``entry_hash = SHA-256(prev_hash || canonical(entry))``, where ``canonical(entry)`` is the
UTF-8 encoding of a canonical JSON document holding the entry's actor, action type, record
type, record id, previous value, new value and SAST timestamp. The ``id`` and the hashes are
not part of the document: the ``prev_hash`` link fixes each entry's place in the chain.

The canonical JSON must come out byte-identical when an entry is re-read from PostgreSQL for
the integrity check, so values are normalised before they are stored:

* object keys are sorted by code point; no insignificant whitespace;
* every number is rendered from its exact decimal value with trailing zeros removed
  (``1``, ``1.0`` and ``1E+0`` all render as ``1``), because ``jsonb`` keeps numbers as
  ``numeric`` and does not preserve their original spelling;
* strings are refused if PostgreSQL ``jsonb`` cannot hold them (NUL characters) or they are not
  valid Unicode (lone surrogates);
* ``datetime`` values must be timezone-aware and are stored as ISO 8601 in SAST.

The stored ``jsonb`` is the parse of the canonical text, so reading it back as text and
re-canonicalising it gives the same bytes.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from datetime import date, datetime
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from roadfix_common.clock import to_sast, to_second

SHA256_BYTES = 32
GENESIS_HASH = bytes(SHA256_BYTES)
"""``prev_hash`` of the first entry in the chain."""


def normalise(value: Any) -> Any:
    """Convert ``value`` to a JSON tree of dict, list, str, bool, ``None`` and ``Decimal``.

    Raises ``TypeError`` for values with no JSON form and ``ValueError`` for values that
    PostgreSQL ``jsonb`` cannot store exactly.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return normalise(value.value)
    if isinstance(value, str):
        return _checked_string(value)
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Audit_Log values cannot hold the non-finite number {value!r}")
        return Decimal(repr(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Audit_Log values cannot hold the non-finite number {value!r}")
        return value
    if isinstance(value, datetime):
        return to_sast(value).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, BaseModel):
        return normalise(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(key, Enum):
                key = key.value
            if not isinstance(key, str):
                raise TypeError(f"Audit_Log object keys must be strings, got {type(key).__name__}")
            result[_checked_string(key)] = normalise(item)
        return result
    if isinstance(value, (list, tuple)):
        return [normalise(item) for item in value]
    raise TypeError(f"{type(value).__name__} has no Audit_Log JSON form")


def _checked_string(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Audit_Log strings cannot contain NUL characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Audit_Log strings must be valid Unicode") from exc
    return value


def _number(value: Decimal) -> str:
    if value.is_zero():
        return "0"  # PostgreSQL numeric has no negative zero
    # A context as precise as the value itself, so normalising never rounds.
    exact = Context(prec=max(len(value.as_tuple().digits), 1), Emax=MAX_EMAX, Emin=MIN_EMIN)
    return str(value.normalize(exact))


def _encode(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, Decimal):
        return _number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        items = sorted(value.items())
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{_encode(v)}" for k, v in items) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_encode(item) for item in value) + "]"
    raise TypeError(f"{type(value).__name__} is not a normalised Audit_Log value")


def canonical_json(value: Any) -> str:
    """Canonical JSON text of ``value`` (normalised first)."""
    return _encode(normalise(value))


def parse_stored_json(text: str | None) -> Any:
    """Parse ``jsonb::text`` read back from PostgreSQL into a normalised tree."""
    if text is None:
        return None
    return json.loads(text, parse_float=Decimal, parse_int=Decimal)


def canonical_entry(
    *,
    occurred_at: datetime,
    actor: str,
    action_type: str,
    record_type: str,
    record_id: str,
    previous_value: Any,
    new_value: Any,
) -> bytes:
    """``canonical(entry)``: the UTF-8 canonical JSON of the hashed entry fields."""
    document = {
        "action_type": str(action_type),
        "actor": actor,
        "new_value": new_value,
        "occurred_at": to_second(occurred_at).isoformat(),
        "previous_value": previous_value,
        "record_id": record_id,
        "record_type": record_type,
    }
    return canonical_json(document).encode("utf-8")


def chain_hash(prev_hash: bytes, canonical: bytes) -> bytes:
    """``SHA-256(prev_hash || canonical)``."""
    if len(prev_hash) != SHA256_BYTES:
        raise ValueError(f"prev_hash must be {SHA256_BYTES} bytes, got {len(prev_hash)}")
    return hashlib.sha256(prev_hash + canonical).digest()
