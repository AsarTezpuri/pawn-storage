"""Composition of host session validation and signed storage assertions."""
from __future__ import annotations
from .host_auth import HostActorAssertion
from .host_auth_security import TrustedHostActorSecurity
from .host_identity import HostSessionIdentity, HostSessionValidationError, HostSessionValidator

class TrustedHostActorAssertionBoundary:
    """Issue project-scoped assertions only from deployment-validated sessions."""
    def __init__(self, *, session_validator: HostSessionValidator, security: TrustedHostActorSecurity) -> None:
        if session_validator is None or not callable(getattr(session_validator, "validate_session", None)):
            raise ValueError("session_validator must provide validate_session(session)")
        if not isinstance(security, TrustedHostActorSecurity):
            raise ValueError("security must be a TrustedHostActorSecurity")
        self.session_validator = session_validator
        self.security = security

    def issue_assertion(self, session: object, *, project_id: str) -> HostActorAssertion:
        """Validate the host session first, then issue a short-lived signed assertion."""
        verified = self.session_validator.validate_session(session)
        if not isinstance(verified, HostSessionIdentity):
            raise HostSessionValidationError("session validator did not return a verified HostSessionIdentity")
        return self.security.issuer.issue(
            actor_identity=verified.identity,
            project_id=project_id,
            authentication_method=verified.authentication_method,
        )
