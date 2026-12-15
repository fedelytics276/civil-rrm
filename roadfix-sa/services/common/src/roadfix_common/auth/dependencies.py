"""FastAPI dependencies that enforce IAM in every service (Requirement 17).

Typical use in a service::

    auth = create_authenticator(OidcSettings.from_env(), session_factory)

    @router.get("/incidents/{incident_id}")
    def get_incident(
        incident_id: UUID,
        principal: Principal = Depends(auth.require(Permission.INCIDENT_READ)),
    ) -> IncidentOut:
        incident = load_incident(incident_id)
        auth.authorize(
            principal,
            Permission.INCIDENT_READ,
            ResourceRef("incident", str(incident_id), ResourceScope(authority_id=incident.authority_id)),
        )
        return IncidentOut.model_validate(incident)

``require`` checks the role permission set before the handler runs; ``authorize`` checks the
record's Authority, Contractor or owner scope before any content is returned. Both deny with
403 and a fixed message and record the denied attempt in the Audit_Log.

Authentication (``current_principal``): the bearer token is verified against the Keycloak realm,
roles and Authorities are read from the database (cached at most 5 minutes), every role other
than public reporter must have signed in with MFA, and an account blocked after 5 failed MFA
attempts is refused for 15 minutes.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, sessionmaker

from roadfix_common.audit import AuditLog
from roadfix_common.auth.access import AccessControl
from roadfix_common.auth.bindings import DEFAULT_BINDING_TTL, BindingResolver
from roadfix_common.auth.errors import AccountDisabled, AccountLocked, AuthenticationFailed, MfaRequired
from roadfix_common.auth.lockout import SignInGuard, SignInOutcome
from roadfix_common.auth.permissions import Permission
from roadfix_common.auth.principal import Principal, ResourceRef, principal_for
from roadfix_common.auth.tokens import OidcSettings, OidcTokenVerifier, SigningKeySource
from roadfix_common.clock import Clock

ENDPOINT_RECORD_TYPE = "endpoint"
_MAX_RECORD_ID = 255

_bearer = HTTPBearer(auto_error=False, description="Keycloak OIDC access token")


def _endpoint_id(request: Request) -> str:
    return f"{request.method} {request.url.path}"[:_MAX_RECORD_ID]


class Authenticator:
    """Builds the :class:`Principal` for a request and authorises it."""

    def __init__(
        self,
        *,
        verifier: OidcTokenVerifier,
        resolver: BindingResolver,
        sign_in: SignInGuard,
        access: AccessControl,
    ) -> None:
        self.verifier = verifier
        self.resolver = resolver
        self.sign_in = sign_in
        self.access = access

    def authenticate(self, token: str) -> Principal:
        verified = self.verifier.verify(token)
        account = self.resolver.resolve(verified.subject)
        if not account.is_active:
            raise AccountDisabled()
        principal = principal_for(
            verified.subject, account.bindings, user_id=account.user_id, mfa=verified.mfa
        )
        if principal.requires_mfa:
            if not verified.mfa:
                raise MfaRequired()
            locked_until = self.sign_in.locked_until(verified.subject)
            if locked_until is not None:
                raise AccountLocked(locked_until)
        return principal

    def current_principal(
        self, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
    ) -> Principal:
        """Dependency: the signed-in principal, or 401."""
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise AuthenticationFailed()
        return self.authenticate(credentials.credentials)

    def optional_principal(
        self, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
    ) -> Principal | None:
        """Dependency for functions open to anonymous public reporters; a token, if sent, must be valid."""
        if credentials is None:
            return None
        return self.current_principal(credentials)

    def require(self, permission: Permission) -> Callable[..., Principal]:
        """Dependency: the principal, if its role permission set includes ``permission``."""

        def dependency(request: Request, principal: Principal = Depends(self.current_principal)) -> Principal:
            self.access.require(principal, permission, ResourceRef(ENDPOINT_RECORD_TYPE, _endpoint_id(request)))
            return principal

        dependency.__name__ = f"require_{permission.name.lower()}"
        return dependency

    def authorize(self, principal: Principal, permission: Permission, resource: ResourceRef) -> None:
        """Record-level check; see :meth:`AccessControl.authorize`."""
        self.access.authorize(principal, permission, resource)


def create_authenticator(
    settings: OidcSettings,
    factory: sessionmaker[Session],
    *,
    audit: AuditLog | None = None,
    clock: Clock | None = None,
    binding_ttl: timedelta = DEFAULT_BINDING_TTL,
    key_source: SigningKeySource | None = None,
) -> Authenticator:
    """Wire the verifier, binding cache, sign-in guard and access control on one clock."""
    audit = audit or AuditLog(clock)
    return Authenticator(
        verifier=OidcTokenVerifier(settings, key_source),
        resolver=BindingResolver(factory, clock=audit.clock, ttl=binding_ttl),
        sign_in=SignInGuard(factory, audit),
        access=AccessControl(factory, audit),
    )


class SignInEvent(BaseModel):
    """A multi-factor sign-in outcome reported by the identity provider."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=255)
    outcome: Literal["success", "mfa_failed"]


class SignInDecision(BaseModel):
    allowed: bool
    outcome: SignInOutcome
    consecutive_failures: int
    locked_until: datetime | None = None


def create_sign_in_router(
    guard: SignInGuard,
    *,
    require_identity_provider: Callable[..., Any],
) -> APIRouter:
    """Router exposing ``POST /auth/sign-in-events`` for the Keycloak event listener.

    ``require_identity_provider`` authenticates the caller as the identity provider's service
    account; it is required so the endpoint is never mounted without access control.
    """
    router = APIRouter(prefix="/auth", tags=["auth"])

    @router.post(
        "/sign-in-events",
        response_model=SignInDecision,
        summary="Record a multi-factor sign-in outcome",
        dependencies=[Depends(require_identity_provider)],
    )
    def sign_in_event(event: SignInEvent) -> SignInDecision:
        if event.outcome == SignInOutcome.SUCCESS:
            result = guard.record_success(event.subject)
        else:
            result = guard.record_failure(event.subject)
        return SignInDecision(
            allowed=result.allowed,
            outcome=result.outcome,
            consecutive_failures=result.consecutive_failures,
            locked_until=result.locked_until,
        )

    return router
