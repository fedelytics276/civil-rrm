"""Role bindings read from the database, with a short cache (Requirement 17.9).

Roles and Authorities are taken from ``app_user`` and ``user_role_binding``, never from token
claims, so a Platform_Administrator's change does not wait for tokens to expire. Each
service instance caches a user's bindings for at most ``ttl``; the TTL may not exceed 5
minutes, so a binding loaded before a change is dropped within 5 minutes of the change and
every request made more than 5 minutes after it sees the new permissions.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.auth.principal import RoleBinding
from roadfix_common.clock import Clock, SystemClock

PERMISSION_PROPAGATION_LIMIT = timedelta(minutes=5)
DEFAULT_BINDING_TTL = timedelta(seconds=60)
DEFAULT_CACHE_SIZE = 10_000


@dataclass(frozen=True)
class UserAccess:
    """The account state that authorisation needs."""

    subject: str
    user_id: UUID | None
    """``None`` when the subject has no ``app_user`` row (a public reporter)."""
    is_active: bool
    bindings: tuple[RoleBinding, ...]


class BindingResolver:
    """Loads a subject's account and role bindings, caching each for ``ttl``."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        *,
        clock: Clock | None = None,
        ttl: timedelta = DEFAULT_BINDING_TTL,
        max_entries: int = DEFAULT_CACHE_SIZE,
    ) -> None:
        if not timedelta(0) <= ttl <= PERMISSION_PROPAGATION_LIMIT:
            raise ValueError("the binding cache TTL must be between 0 and 5 minutes (Requirement 17.9)")
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._factory = factory
        self._clock = clock or SystemClock()
        self._ttl = ttl
        self._max_entries = max_entries
        self._cache: dict[str, tuple[datetime, UserAccess]] = {}
        self._lock = threading.Lock()

    def resolve(self, subject: str) -> UserAccess:
        now = self._clock.now()
        with self._lock:
            cached = self._cache.get(subject)
            if cached is not None and cached[0] > now:
                return cached[1]
        access = self.load(subject)
        if self._ttl > timedelta(0):
            with self._lock:
                self._cache.pop(subject, None)
                if len(self._cache) >= self._max_entries:
                    self._evict(now)
                self._cache[subject] = (now + self._ttl, access)
        return access

    def invalidate(self, subject: str | None = None) -> None:
        """Drop one subject's cached bindings, or all of them."""
        with self._lock:
            if subject is None:
                self._cache.clear()
            else:
                self._cache.pop(subject, None)

    def load(self, subject: str) -> UserAccess:
        """Read the account and bindings without the cache."""
        with self._factory() as session:
            rows = session.execute(
                text(
                    "SELECT u.id AS user_id, u.is_active, b.role, b.authority_id, b.contractor_id"
                    " FROM app_user u LEFT JOIN user_role_binding b ON b.user_id = u.id"
                    " WHERE u.subject = :subject ORDER BY b.granted_at, b.id"
                ),
                {"subject": subject},
            ).all()
        if not rows:
            return UserAccess(subject=subject, user_id=None, is_active=True, bindings=())
        bindings = tuple(
            RoleBinding(row.role, authority_id=row.authority_id, contractor_id=row.contractor_id)
            for row in rows
            if row.role is not None
        )
        return UserAccess(subject=subject, user_id=rows[0].user_id, is_active=rows[0].is_active, bindings=bindings)

    def _evict(self, now: datetime) -> None:
        for key in [k for k, (expires, _) in self._cache.items() if expires <= now]:
            del self._cache[key]
        while len(self._cache) >= self._max_entries:
            del self._cache[next(iter(self._cache))]  # oldest insertion first
