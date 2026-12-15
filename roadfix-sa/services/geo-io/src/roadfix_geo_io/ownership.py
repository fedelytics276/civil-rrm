"""Road_Ownership_Map single-owner invariant (Requirement 6.1).

Every change to the Road_Ownership_Map must leave each Road_Segment with exactly one owning
Authority, and that Authority must be registered. The check runs twice on each change:

* :func:`check_single_owner` before the write, on the proposed owners. A change names a
  segment with zero owners, with more than one distinct owner, or with an unregistered owner
  is rejected as a whole with :class:`OwnershipChangeRejected`.
* :func:`verify_stored_owners` after the write, in the same transaction, against what the
  database now holds, so the caller can roll back before committing.

The database backs this up: ``road_segment.owner_authority_id`` is a single NOT NULL foreign
key to ``authority`` (db/migrations 0001).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from enum import StrEnum

from sqlalchemy import Connection, text

from roadfix_common.domain import DomainModel


class OwnershipViolationCode(StrEnum):
    NO_OWNER = "no_owner"
    MULTIPLE_OWNERS = "multiple_owners"
    UNKNOWN_AUTHORITY = "unknown_authority"
    NOT_STORED = "not_stored"
    STORED_OWNER_MISMATCH = "stored_owner_mismatch"


class OwnershipViolation(DomainModel):
    road_segment_id: str
    code: OwnershipViolationCode
    message: str


class OwnershipChangeRejected(Exception):
    """A Road_Ownership_Map change was refused; nothing from it may be kept (Requirement 6.1)."""

    def __init__(self, violations: list[OwnershipViolation]) -> None:
        if not violations:
            raise ValueError("a rejected ownership change needs at least one violation")
        self.violations = list(violations)
        ids = list(dict.fromkeys(v.road_segment_id for v in self.violations))
        shown = ", ".join(ids[:10]) + (", ..." if len(ids) > 10 else "")
        super().__init__(
            f"Road_Ownership_Map change rejected: {len(ids)} Road_Segment(s) would not have exactly "
            f"one registered owning Authority: {shown}"
        )


def check_single_owner(
    owners: Iterable[tuple[str, str | None]],
    authority_ids: Collection[str],
) -> list[OwnershipViolation]:
    """Violations for a proposed change given as ``(road_segment_id, owner_authority_id)`` pairs.

    A segment may appear in several pairs; together they must name exactly one distinct,
    registered owner. ``None`` or an empty owner counts as no owner. Violations are in the
    order each segment first appears.
    """
    proposed: dict[str, set[str]] = {}
    for segment_id, owner in owners:
        named = proposed.setdefault(segment_id, set())
        if owner:
            named.add(owner)
    violations: list[OwnershipViolation] = []
    for segment_id, named in proposed.items():
        if not named:
            violations.append(
                OwnershipViolation(
                    road_segment_id=segment_id,
                    code=OwnershipViolationCode.NO_OWNER,
                    message="the change leaves this Road_Segment without an owning Authority",
                )
            )
        elif len(named) > 1:
            violations.append(
                OwnershipViolation(
                    road_segment_id=segment_id,
                    code=OwnershipViolationCode.MULTIPLE_OWNERS,
                    message=f"the change names {len(named)} owning Authorities: {', '.join(sorted(named))}",
                )
            )
        elif (owner := next(iter(named))) not in authority_ids:
            violations.append(
                OwnershipViolation(
                    road_segment_id=segment_id,
                    code=OwnershipViolationCode.UNKNOWN_AUTHORITY,
                    message=f"owning Authority {owner!r} is not registered on the Platform",
                )
            )
    return violations


_STORED_OWNERS = text(
    """
    SELECT r.id, r.owner_authority_id, a.id IS NOT NULL AS registered
    FROM road_segment r
    LEFT JOIN authority a ON a.id = r.owner_authority_id
    WHERE r.id = ANY(CAST(:ids AS text[]))
    """
)


def verify_stored_owners(connection: Connection, expected: Mapping[str, str]) -> list[OwnershipViolation]:
    """Violations between ``expected`` owners (segment id to Authority id) and the stored rows."""
    if not expected:
        return []
    stored: dict[str, list[tuple[str | None, bool]]] = {}
    for row in connection.execute(_STORED_OWNERS, {"ids": list(expected)}):
        stored.setdefault(row.id, []).append((row.owner_authority_id, row.registered))
    violations: list[OwnershipViolation] = []
    for segment_id, owner in expected.items():
        rows = stored.get(segment_id, [])
        if not rows:
            code, message = OwnershipViolationCode.NOT_STORED, "the Road_Segment was not stored"
        elif len(rows) > 1 or rows[0] != (owner, True):
            code = OwnershipViolationCode.STORED_OWNER_MISMATCH
            message = f"stored owners {[r[0] for r in rows]} do not match the single owner {owner!r}"
        else:
            continue
        violations.append(OwnershipViolation(road_segment_id=segment_id, code=code, message=message))
    return violations
