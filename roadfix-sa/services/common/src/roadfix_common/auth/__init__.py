"""IAM enforcement for RoadFix SA services (Requirements 15.5, 16.5, 16.8, 17, 28.1).

* :mod:`~roadfix_common.auth.permissions`: the 11 roles' permission sets and record scopes.
* :class:`Principal` / :class:`ResourceScope`: the pure allow/deny decision.
* :class:`OidcTokenVerifier`: Keycloak access-token validation and MFA detection.
* :class:`BindingResolver`: roles and Authorities from the database, cached at most 5 minutes.
* :class:`SignInGuard`: 15-minute block after 5 consecutive MFA failures, kept in the Audit_Log.
* :class:`AccessControl`: deny with no content and record the attempt in the Audit_Log.
* :class:`RoleAdministration`: audited role and Authority changes.
* :class:`Authenticator`: the FastAPI dependencies (``current_principal``, ``require``).
* :func:`create_role_admin_router`: Platform_Administrator user and role-binding endpoints.
* :func:`create_session_router`: ``GET /auth/me``, the caller's own roles for portal navigation.
"""

from roadfix_common.auth.access import AccessControl
from roadfix_common.auth.admin import (
    ROLE_BINDING_RECORD_TYPE,
    USER_ACCOUNT_RECORD_TYPE,
    RoleAdministration,
    RoleBindingConflict,
    RoleBindingNotFound,
    StoredRoleBinding,
    UserAccount,
)
from roadfix_common.auth.admin_api import (
    RoleBindingRequest,
    StoredRoleBindingView,
    UserAccountView,
    create_role_admin_router,
)
from roadfix_common.auth.bindings import (
    DEFAULT_BINDING_TTL,
    PERMISSION_PROPAGATION_LIMIT,
    BindingResolver,
    UserAccess,
)
from roadfix_common.auth.dependencies import (
    ENDPOINT_RECORD_TYPE,
    Authenticator,
    SignInDecision,
    SignInEvent,
    create_authenticator,
    create_sign_in_router,
)
from roadfix_common.auth.errors import (
    INSUFFICIENT_PERMISSION_MESSAGE,
    MFA_REQUIRED_MESSAGE,
    AccessDenied,
    AccountDisabled,
    AccountLocked,
    AuthenticationFailed,
    InvalidToken,
    MfaRequired,
)
from roadfix_common.auth.lockout import (
    LOCKOUT_DURATION,
    LOCKOUT_RECORD_TYPE,
    MAX_CONSECUTIVE_MFA_FAILURES,
    SIGN_IN_RECORD_TYPE,
    SignInGuard,
    SignInOutcome,
    SignInResult,
)
from roadfix_common.auth.permissions import (
    AUTHORITY_SCOPED_ROLES,
    ROLE_PERMISSIONS,
    Permission,
    Scope,
    permissions_of,
)
from roadfix_common.auth.principal import (
    PUBLIC_REPORTER_BINDING,
    UNSCOPED,
    Decision,
    DenialReason,
    Principal,
    ResourceRef,
    ResourceScope,
    RoleBinding,
    principal_for,
)
from roadfix_common.auth.session import PrincipalView, RoleBindingView, create_session_router, principal_view
from roadfix_common.auth.tokens import OidcSettings, OidcTokenVerifier, SigningKeySource, VerifiedToken
from roadfix_common.domain.enums import Role

__all__ = [
    "AUTHORITY_SCOPED_ROLES",
    "DEFAULT_BINDING_TTL",
    "ENDPOINT_RECORD_TYPE",
    "INSUFFICIENT_PERMISSION_MESSAGE",
    "LOCKOUT_DURATION",
    "LOCKOUT_RECORD_TYPE",
    "MAX_CONSECUTIVE_MFA_FAILURES",
    "MFA_REQUIRED_MESSAGE",
    "PERMISSION_PROPAGATION_LIMIT",
    "PUBLIC_REPORTER_BINDING",
    "ROLE_BINDING_RECORD_TYPE",
    "ROLE_PERMISSIONS",
    "SIGN_IN_RECORD_TYPE",
    "UNSCOPED",
    "USER_ACCOUNT_RECORD_TYPE",
    "AccessControl",
    "AccessDenied",
    "AccountDisabled",
    "AccountLocked",
    "AuthenticationFailed",
    "Authenticator",
    "BindingResolver",
    "Decision",
    "DenialReason",
    "InvalidToken",
    "MfaRequired",
    "OidcSettings",
    "OidcTokenVerifier",
    "Permission",
    "Principal",
    "PrincipalView",
    "ResourceRef",
    "ResourceScope",
    "Role",
    "RoleAdministration",
    "RoleBindingRequest",
    "StoredRoleBindingView",
    "UserAccount",
    "UserAccountView",
    "create_role_admin_router",
    "RoleBinding",
    "RoleBindingConflict",
    "RoleBindingNotFound",
    "RoleBindingView",
    "Scope",
    "SignInDecision",
    "SignInEvent",
    "SignInGuard",
    "SignInOutcome",
    "SignInResult",
    "SigningKeySource",
    "StoredRoleBinding",
    "UserAccess",
    "VerifiedToken",
    "create_authenticator",
    "create_session_router",
    "create_sign_in_router",
    "permissions_of",
    "principal_view",
]
