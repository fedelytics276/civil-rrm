"""OIDC access-token validation against the Keycloak realm (Requirement 17.4).

Tokens are verified with the realm's published signing keys (JWKS): signature, ``iss``,
``aud``, ``exp``/``nbf``/``iat`` and ``sub`` are all required. Only asymmetric algorithms are
accepted, so a token signed with ``none`` or an HMAC secret is refused.

Whether the sign-in passed MFA is read from the token: Keycloak adds ``amr`` (authentication
methods, e.g. ``["pwd", "otp"]``) through its "Authentication Method Reference" mapper and
``acr`` (the level of assurance reached by the step-up flow). Either is accepted, with the
values configured in :class:`OidcSettings`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import jwt

from roadfix_common.auth.errors import InvalidToken

ISSUER_ENV = "ROADFIX_OIDC_ISSUER"
AUDIENCE_ENV = "ROADFIX_OIDC_AUDIENCE"
JWKS_URL_ENV = "ROADFIX_OIDC_JWKS_URL"
MFA_ACR_VALUES_ENV = "ROADFIX_OIDC_MFA_ACR_VALUES"
MFA_AMR_VALUES_ENV = "ROADFIX_OIDC_MFA_AMR_VALUES"

DEFAULT_MFA_AMR_VALUES = frozenset({"otp", "mfa", "hwk", "webauthn"})
"""RFC 8176 / Keycloak method references that prove a second factor."""
ALLOWED_ALGORITHMS = frozenset({"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"})
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_MAX_SUBJECT_LENGTH = 255


def _csv(raw: str | None) -> frozenset[str]:
    return frozenset(part.strip() for part in (raw or "").split(",") if part.strip())


@dataclass(frozen=True)
class OidcSettings:
    """Where tokens come from and what they must contain."""

    issuer: str
    """Realm issuer, e.g. ``https://iam.roadfix.gov.za/realms/roadfix``."""
    audience: str
    """Client id the token must be issued for (Keycloak audience mapper)."""
    jwks_url: str | None = None
    algorithms: tuple[str, ...] = ("RS256",)
    mfa_acr_values: frozenset[str] = frozenset()
    mfa_amr_values: frozenset[str] = DEFAULT_MFA_AMR_VALUES
    leeway_seconds: int = 30
    jwks_cache_seconds: int = 300

    def __post_init__(self) -> None:
        _require_https(self.issuer, "issuer")
        if self.jwks_url is not None:
            _require_https(self.jwks_url, "jwks_url")
        if not self.audience:
            raise ValueError("audience is required")
        if not self.algorithms or not set(self.algorithms) <= ALLOWED_ALGORITHMS:
            raise ValueError(f"algorithms must be a non-empty subset of {sorted(ALLOWED_ALGORITHMS)}")
        if not 0 <= self.leeway_seconds <= 120:
            raise ValueError("leeway_seconds must be between 0 and 120")
        if not self.mfa_acr_values and not self.mfa_amr_values:
            raise ValueError("configure mfa_acr_values or mfa_amr_values so MFA can be detected")
        object.__setattr__(self, "mfa_acr_values", frozenset(self.mfa_acr_values))
        object.__setattr__(self, "mfa_amr_values", frozenset(self.mfa_amr_values))

    @property
    def resolved_jwks_url(self) -> str:
        """The configured JWKS URL, or Keycloak's certs endpoint under the issuer."""
        return self.jwks_url or f"{self.issuer.rstrip('/')}/protocol/openid-connect/certs"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OidcSettings:
        source = os.environ if env is None else env
        missing = [name for name in (ISSUER_ENV, AUDIENCE_ENV) if not source.get(name)]
        if missing:
            raise RuntimeError(f"{', '.join(missing)} not set")
        amr = source.get(MFA_AMR_VALUES_ENV)
        return cls(
            issuer=source[ISSUER_ENV],
            audience=source[AUDIENCE_ENV],
            jwks_url=source.get(JWKS_URL_ENV) or None,
            mfa_acr_values=_csv(source.get(MFA_ACR_VALUES_ENV)),
            mfa_amr_values=DEFAULT_MFA_AMR_VALUES if amr is None else _csv(amr),
        )


def _require_https(url: str, name: str) -> None:
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS:
        return  # local development realm only
    raise ValueError(f"{name} must be an https URL")


class SigningKeySource(Protocol):
    """Finds the key that signed a token; :class:`jwt.PyJWKClient` in production."""

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK: ...


@dataclass(frozen=True)
class VerifiedToken:
    subject: str
    mfa: bool
    claims: Mapping[str, Any]


class OidcTokenVerifier:
    """Verifies bearer access tokens issued by the configured realm."""

    def __init__(self, settings: OidcSettings, key_source: SigningKeySource | None = None) -> None:
        self.settings = settings
        self._keys: SigningKeySource = key_source or jwt.PyJWKClient(
            settings.resolved_jwks_url, cache_keys=True, lifespan=settings.jwks_cache_seconds
        )

    def verify(self, token: str) -> VerifiedToken:
        """Return the verified subject and MFA flag, or raise :class:`InvalidToken`."""
        try:
            key = self._keys.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key=key,
                algorithms=list(self.settings.algorithms),
                audience=self.settings.audience,
                issuer=self.settings.issuer,
                leeway=self.settings.leeway_seconds,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidToken() from exc
        subject = claims.get("sub")
        if not isinstance(subject, str) or not 1 <= len(subject) <= _MAX_SUBJECT_LENGTH:
            raise InvalidToken()
        # Keycloak marks access tokens "Bearer"; ID and refresh tokens must not be accepted.
        if claims.get("typ", "Bearer") != "Bearer":
            raise InvalidToken()
        return VerifiedToken(subject=subject, mfa=self._passed_mfa(claims), claims=claims)

    def _passed_mfa(self, claims: Mapping[str, Any]) -> bool:
        acr = claims.get("acr")
        if isinstance(acr, str) and acr in self.settings.mfa_acr_values:
            return True
        amr = claims.get("amr")
        methods = {amr} if isinstance(amr, str) else set(amr) if isinstance(amr, list) else set()
        return bool({m for m in methods if isinstance(m, str)} & self.settings.mfa_amr_values)
