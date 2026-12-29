"""Fail-closed authentication of actors at the trusted-host boundary."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .project import CreatorIdentity


class HostActorAuthenticationError(ValueError):
    """The trusted host could not authenticate or authorize an actor."""


@dataclass(frozen=True, slots=True)
class HostActorAssertion:
    """A host-issued, proof-bearing assertion; never accept raw request identity."""

    assertion_id: str
    actor_identity: CreatorIdentity
    project_id: str
    issued_at: datetime
    expires_at: datetime
    authentication_method: str
    proof_reference: str
    host_issuer: str = ""
    audience: str = ""
    key_id: str = ""
    proof_signature: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.assertion_id, str) or not self.assertion_id.strip():
            raise ValueError("assertion_id must be a non-empty string")
        if not isinstance(self.actor_identity, CreatorIdentity):
            raise ValueError("actor_identity must be a CreatorIdentity")
        if (
            not isinstance(self.project_id, str)
            or not self.project_id.strip()
            or "\x00" in self.project_id
        ):
            raise ValueError("project_id must be a non-empty identifier")
        for name in ("issued_at", "expires_at"):
            value = getattr(self, name)
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
        if self.expires_at <= self.issued_at:
            raise ValueError("expires_at must be later than issued_at")
        for name in ("authentication_method", "proof_reference"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        for name in ("host_issuer", "audience", "key_id", "proof_signature"):
            if not isinstance(getattr(self, name), str):
                raise ValueError(f"{name} must be a string")


@dataclass(frozen=True, slots=True)
class AuthenticatedHostActor:
    """An assertion accepted by the configured trusted-host proof verifier."""

    actor_identity: CreatorIdentity
    project_id: str
    authenticated_at: datetime
    expires_at: datetime
    authentication_method: str
    verification_reference: str

    def __post_init__(self) -> None:
        if not isinstance(self.actor_identity, CreatorIdentity):
            raise ValueError("actor_identity must be a CreatorIdentity")
        if not isinstance(self.project_id, str) or not self.project_id.strip():
            raise ValueError("project_id must be a non-empty identifier")
        for name in ("authenticated_at", "expires_at"):
            value = getattr(self, name)
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
        if self.expires_at <= self.authenticated_at:
            raise ValueError("authenticated actor context must not already be expired")
        for name in ("authentication_method", "verification_reference"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")

    def assert_valid_for(self, *, project_id: str, at: datetime) -> None:
        """Re-check expiry and project scope immediately before a protected operation."""
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
            raise HostActorAuthenticationError("operation time must be timezone-aware")
        if self.project_id != project_id:
            raise HostActorAuthenticationError("authenticated actor is not scoped to this project")
        if at < self.authenticated_at or at >= self.expires_at:
            raise HostActorAuthenticationError("authenticated actor context is not currently valid")


class HostActorProofVerifier(Protocol):
    """Trusted host adapter contract for authenticating host-issued assertions."""

    def verify(self, assertion: HostActorAssertion) -> bool:
        """Return True only when the host-issued assertion proof is authentic."""
        ...


class TrustedHostActorAuthenticator:
    """Verify host-issued assertions and bind them to one project and time window."""

    def __init__(self, proof_verifier: HostActorProofVerifier) -> None:
        if proof_verifier is None or not callable(getattr(proof_verifier, "verify", None)):
            raise ValueError("proof_verifier must provide verify(assertion)")
        self.proof_verifier = proof_verifier

    def authenticate(
        self, assertion: HostActorAssertion, *, project_id: str, at: datetime
    ) -> AuthenticatedHostActor:
        if not isinstance(assertion, HostActorAssertion):
            raise HostActorAuthenticationError("a structured host-issued actor assertion is required")
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
            raise HostActorAuthenticationError("authentication time must be timezone-aware")
        if assertion.project_id != project_id:
            raise HostActorAuthenticationError("actor assertion is not scoped to this project")
        if at < assertion.issued_at or at >= assertion.expires_at:
            raise HostActorAuthenticationError("actor assertion is not currently valid")
        try:
            verified = self.proof_verifier.verify(assertion)
        except Exception as exc:
            raise HostActorAuthenticationError("actor assertion proof verification failed") from exc
        if verified is not True:
            raise HostActorAuthenticationError("actor assertion proof was not authenticated")
        return AuthenticatedHostActor(
            actor_identity=assertion.actor_identity,
            project_id=assertion.project_id,
            authenticated_at=at,
            expires_at=assertion.expires_at,
            authentication_method=assertion.authentication_method,
            verification_reference=assertion.proof_reference,
        )
