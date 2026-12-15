"""Authentication and authorisation failures as FastAPI ``HTTPException`` subclasses.

Every response carries a fixed message and never any content of the requested record
(Requirement 17.7). The reason for a denial is kept on the exception for the Audit_Log only.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import HTTPException, status

from roadfix_common.auth.principal import DenialReason

INSUFFICIENT_PERMISSION_MESSAGE = "Insufficient permission: you do not have access to this record or function."
AUTHENTICATION_REQUIRED_MESSAGE = "Sign-in is required."
INVALID_TOKEN_MESSAGE = "The access token is invalid or has expired."
MFA_REQUIRED_MESSAGE = "Multi-factor authentication is required before this account can use the Platform."
ACCOUNT_DISABLED_MESSAGE = "This account is disabled."
ACCOUNT_LOCKED_MESSAGE = (
    "Sign-in is blocked after 5 consecutive failed multi-factor attempts. Try again after {until}."
)


class AuthenticationFailed(HTTPException):
    """The caller is not signed in, or the sign-in does not meet the Platform's rules (401)."""

    def __init__(self, message: str = AUTHENTICATION_REQUIRED_MESSAGE, *, error: str = "invalid_token") -> None:
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=message,
            headers={"WWW-Authenticate": f'Bearer error="{error}"'},
        )


class InvalidToken(AuthenticationFailed):
    def __init__(self) -> None:
        super().__init__(INVALID_TOKEN_MESSAGE)


class MfaRequired(AuthenticationFailed):
    """A non-public role signed in without MFA (Requirement 17.4).

    ``insufficient_user_authentication`` is the RFC 9470 step-up error code.
    """

    def __init__(self) -> None:
        super().__init__(MFA_REQUIRED_MESSAGE, error="insufficient_user_authentication")


class AccountDisabled(AuthenticationFailed):
    def __init__(self) -> None:
        super().__init__(ACCOUNT_DISABLED_MESSAGE)


class AccountLocked(AuthenticationFailed):
    """Sign-in blocked for 15 minutes after 5 consecutive MFA failures (Requirement 17.8)."""

    def __init__(self, locked_until: datetime) -> None:
        super().__init__(ACCOUNT_LOCKED_MESSAGE.format(until=locked_until.isoformat()))
        self.locked_until = locked_until


class AccessDenied(HTTPException):
    """The request is outside the user's role permission set or Authority scope (403)."""

    def __init__(self, reason: DenialReason) -> None:
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=INSUFFICIENT_PERMISSION_MESSAGE)
        self.reason = reason
