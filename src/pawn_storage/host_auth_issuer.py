"""Trusted-host issuance of short-lived HMAC actor assertions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable
from uuid import uuid4

from .host_auth import HostActorAssertion
from .host_auth_hmac import HostAssertionKeyResolver, sign_host_actor_assertion
from .project import CreatorIdentity


class HostActorAssertionIssuanceError(RuntimeError):
    """The trusted host could not safely issue an actor assertion."""


class HMACHostActorAssertionIssuer:
    """Issue short-lived, project-bound assertions for already-authenticated actors.

    This component does not authenticate end users. The caller must supply a
    CreatorIdentity obtained from the trusted host's successful identity
    provider/session validation, never from request JSON or client headers.
    """

    def __init__(
        self,
        *,
        key_resolver: HostAssertionKeyResolver,
        key_id: str,
        host_issuer: str,
        audience: str,
        lifetime: timedelta = timedelta(minutes=2),
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if key_resolver is None or not callable(getattr(key_resolver, "get_key", None)):
            raise ValueError("key_resolver must provide get_key(key_id)")
        for name, value in (("key_id", key_id), ("host_issuer", host_issuer), ("audience", audience)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if not isinstance(lifetime, timedelta) or lifetime <= timedelta(0) or lifetime > timedelta(minutes=5):
            raise ValueError("lifetime must be positive and no longer than five minutes")
        if clock is not None and not callable(clock):
            raise ValueError("clock must be callable")
        self.key_resolver = key_resolver
        self.key_id = key_id
        self.host_issuer = host_issuer
        self.audience = audience
        self.lifetime = lifetime
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def issue(
        self,
        *,
        actor_identity: CreatorIdentity,
        project_id: str,
        authentication_method: str,
    ) -> HostActorAssertion:
        """Issue a signed assertion for a trusted, already-authenticated identity."""
        if not isinstance(actor_identity, CreatorIdentity):
            raise HostActorAssertionIssuanceError("a verified CreatorIdentity is required")
        if not isinstance(project_id, str) or not project_id.strip() or "\x00" in project_id:
            raise HostActorAssertionIssuanceError("a valid project scope is required")
        if not isinstance(authentication_method, str) or not authentication_method.strip():
            raise HostActorAssertionIssuanceError("authentication_method is required")
        try:
            issued_at = self.clock()
        except Exception as exc:
            raise HostActorAssertionIssuanceError("trusted host clock is unavailable") from exc
        if not isinstance(issued_at, datetime) or issued_at.tzinfo is None or issued_at.utcoffset() is None:
            raise HostActorAssertionIssuanceError("trusted host clock must return a timezone-aware datetime")
        expires_at = issued_at + self.lifetime
        assertion_id = uuid4().hex
        try:
            key = self.key_resolver.get_key(self.key_id)
        except Exception as exc:
            raise HostActorAssertionIssuanceError("host assertion signing key is unavailable") from exc
        if not isinstance(key, bytes) or len(key) < 32:
            raise HostActorAssertionIssuanceError("host assertion signing key is unavailable")
        unsigned = HostActorAssertion(
            assertion_id=assertion_id,
            actor_identity=actor_identity,
            project_id=project_id,
            issued_at=issued_at,
            expires_at=expires_at,
            authentication_method=authentication_method,
            proof_reference=f"host-assertion:{assertion_id}",
            host_issuer=self.host_issuer,
            audience=self.audience,
            key_id=self.key_id,
        )
        signature = sign_host_actor_assertion(unsigned, key)
        return HostActorAssertion(
            assertion_id=unsigned.assertion_id,
            actor_identity=unsigned.actor_identity,
            project_id=unsigned.project_id,
            issued_at=unsigned.issued_at,
            expires_at=unsigned.expires_at,
            authentication_method=unsigned.authentication_method,
            proof_reference=unsigned.proof_reference,
            host_issuer=unsigned.host_issuer,
            audience=unsigned.audience,
            key_id=unsigned.key_id,
            proof_signature=signature,
        )
