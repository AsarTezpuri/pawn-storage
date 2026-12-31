"""Deployment-owned host session validation adapter.

This module deliberately does not parse bearer tokens, decode JWTs, or trust
request claims. The injected callback must validate the actual host session
with the deployment's identity-provider SDK and return a typed identity only
after provider-specific issuer, audience, signature, expiry, nonce/state and
session revocation checks have succeeded.
"""
from __future__ import annotations
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from .project import CreatorIdentity

class HostSessionValidationError(RuntimeError):
    """A host session could not be verified by the configured identity provider."""

@dataclass(frozen=True, slots=True)
class HostSessionIdentity:
    """Identity and authentication method returned by a trusted session validator."""
    identity: CreatorIdentity
    authentication_method: str
    def __post_init__(self) -> None:
        if not isinstance(self.identity, CreatorIdentity):
            raise ValueError("identity must be a verified CreatorIdentity")
        if not isinstance(self.authentication_method, str) or not self.authentication_method.strip():
            raise ValueError("authentication_method must be non-empty")

class HostSessionValidator(Protocol):
    def validate_session(self, session: object) -> HostSessionIdentity:
        """Validate an opaque host session and return its verified identity."""

class CallbackHostSessionValidator:
    """Adapt a deployment's OIDC/session SDK without accepting client claims."""
    def __init__(self, validate: Callable[[object], HostSessionIdentity]) -> None:
        if not callable(validate):
            raise ValueError("validate must be a host identity-provider session validator")
        self._validate = validate

    def validate_session(self, session: object) -> HostSessionIdentity:
        if session is None or (isinstance(session, str) and not session.strip()) or (isinstance(session, bytes) and not session.strip()):
            raise HostSessionValidationError("a non-empty authenticated host session is required")
        try:
            result = self._validate(session)
        except Exception as exc:
            raise HostSessionValidationError("host identity-provider session validation failed") from exc
        if not isinstance(result, HostSessionIdentity):
            raise HostSessionValidationError("identity provider did not return a verified HostSessionIdentity")
        return result
