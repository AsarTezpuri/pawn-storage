"""Concrete HMAC-SHA256 proof verifier for trusted-host actor assertions."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from typing import Protocol

from .host_auth import HostActorAssertion


class HostAssertionKeyResolver(Protocol):
    def get_key(self, key_id: str) -> bytes | None:
        """Resolve an active key from deployment-owned secret management."""


class HostAssertionReplayGuard(Protocol):
    def claim_once(self, assertion_id: str, expires_at: datetime) -> bool:
        """Atomically claim an assertion ID until expiry in durable storage."""


def _canonical_payload(assertion: HostActorAssertion) -> bytes:
    claims = {
        "assertion_id": assertion.assertion_id,
        "actor_issuer": assertion.actor_identity.issuer,
        "actor_subject": assertion.actor_identity.subject,
        "project_id": assertion.project_id,
        "issued_at": assertion.issued_at.astimezone(timezone.utc).isoformat(),
        "expires_at": assertion.expires_at.astimezone(timezone.utc).isoformat(),
        "authentication_method": assertion.authentication_method,
        "proof_reference": assertion.proof_reference,
        "host_issuer": assertion.host_issuer,
        "audience": assertion.audience,
        "key_id": assertion.key_id,
    }
    return json.dumps(claims, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_host_actor_assertion(assertion: HostActorAssertion, key: bytes) -> str:
    """Create the URL-safe HMAC-SHA256 signature; key retrieval remains external."""
    if not isinstance(assertion, HostActorAssertion):
        raise ValueError("assertion must be a HostActorAssertion")
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("host assertion HMAC key must contain at least 32 bytes")
    digest = hmac.new(key, _canonical_payload(assertion), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


class HMACHostActorProofVerifier:
    """Verify issuer- and audience-bound assertions and reject replayed IDs.

    The key resolver and replay guard are mandatory injected deployment
    boundaries. A process-local replay set is not sufficient in deployment.
    """

    def __init__(
        self,
        *,
        key_resolver: HostAssertionKeyResolver,
        replay_guard: HostAssertionReplayGuard,
        expected_issuer: str,
        expected_audience: str,
        max_assertion_lifetime: timedelta = timedelta(minutes=5),
    ) -> None:
        if key_resolver is None or not callable(getattr(key_resolver, "get_key", None)):
            raise ValueError("key_resolver must provide get_key(key_id)")
        if replay_guard is None or not callable(getattr(replay_guard, "claim_once", None)):
            raise ValueError("replay_guard must provide atomic claim_once(assertion_id, expires_at)")
        if not isinstance(expected_issuer, str) or not expected_issuer.strip():
            raise ValueError("expected_issuer must be non-empty")
        if not isinstance(expected_audience, str) or not expected_audience.strip():
            raise ValueError("expected_audience must be non-empty")
        if not isinstance(max_assertion_lifetime, timedelta) or max_assertion_lifetime <= timedelta(0):
            raise ValueError("max_assertion_lifetime must be a positive timedelta")
        self.key_resolver = key_resolver
        self.replay_guard = replay_guard
        self.expected_issuer = expected_issuer
        self.expected_audience = expected_audience
        self.max_assertion_lifetime = max_assertion_lifetime

    def verify(self, assertion: HostActorAssertion) -> bool:
        if not isinstance(assertion, HostActorAssertion):
            return False
        if (
            assertion.host_issuer != self.expected_issuer
            or assertion.audience != self.expected_audience
            or not assertion.key_id.strip()
            or not assertion.proof_signature.strip()
            or assertion.expires_at - assertion.issued_at > self.max_assertion_lifetime
        ):
            return False
        key = self.key_resolver.get_key(assertion.key_id)
        if not isinstance(key, bytes) or len(key) < 32:
            return False
        expected = sign_host_actor_assertion(assertion, key)
        if not hmac.compare_digest(expected, assertion.proof_signature):
            return False
        return self.replay_guard.claim_once(assertion.assertion_id, assertion.expires_at)
