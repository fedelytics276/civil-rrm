"""Report reference numbers (Requirement 4.1).

Format ``RF-XXXXX-XXXXX``: 10 random Crockford base32 characters (50 bits), with no I, L, O or
U, so a reference can be read out over the phone or typed on a USSD keypad without confusion.
Uniqueness is enforced by the database; a collision is retried with a new number.
"""

from __future__ import annotations

import re
import secrets

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_GROUP = 5
REFERENCE_PATTERN = re.compile(rf"^RF-[{_ALPHABET}]{{{_GROUP}}}-[{_ALPHABET}]{{{_GROUP}}}$")
_CONFUSABLE = str.maketrans({"I": "1", "L": "1", "O": "0"})


def new_reference_number() -> str:
    chars = "".join(secrets.choice(_ALPHABET) for _ in range(2 * _GROUP))
    return f"RF-{chars[:_GROUP]}-{chars[_GROUP:]}"


def normalise_reference(value: str) -> str | None:
    """A reference as typed (any case, ``I``/``L``/``O`` for ``1``/``0``, missing dashes), or ``None``."""
    compact = re.sub(r"[\s-]", "", value.upper()).translate(_CONFUSABLE)
    if len(compact) == 2 * _GROUP + 2 and compact.startswith("RF"):
        compact = compact[2:]
    if len(compact) != 2 * _GROUP:
        return None
    candidate = f"RF-{compact[:_GROUP]}-{compact[_GROUP:]}"
    return candidate if REFERENCE_PATTERN.match(candidate) else None
