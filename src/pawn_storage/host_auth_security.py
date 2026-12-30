"""Safe composition factory for trusted-host HMAC actor security."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from .host_auth import TrustedHostActorAuthenticator
from .host_auth_hmac import (
    HMACHostActorProofVerifier,
    HostAssertionKeyResolver,
    HostAssertionReplayGuard,
)
from .host_auth_issuer import HMACHostActorAssertionIssuer


@dataclass(frozen=True, slots=True)
class TrustedHostActorSecurity:
    """Issuer and verifier configured with one consistent trust boundary."""

    issuer: HMACHostActorAssertionIssuer
    authenticator: TrustedHostActorAuthenticator


def build_trusted_host_actor_security(
    *,
    key_resolver: HostAssertionKeyResolver,
    replay_guard: HostAssertionReplayGuard,
    key_id: str,
    host_issuer: str,
    audience: str,
    assertion_lifetime: timedelta = timedelta(minutes=2),
    max_assertion_lifetime: timedelta = timedelta(minutes=5),
    clock: Callable[[], datetime] | None = None,
) -> TrustedHostActorSecurity:
    """Build a matched issuer/authenticator pair without embedding credentials.

    The same issuer, audience, key resolver and lifetime policy are applied to
    both sides. Secret storage, replay persistence, identity-provider
    authentication and authorization remain injected deployment boundaries.
    """
    if not isinstance(assertion_lifetime, timedelta) or assertion_lifetime <= timedelta(0):
        raise ValueError("assertion_lifetime must be a positive timedelta")
    if not isinstance(max_assertion_lifetime, timedelta) or max_assertion_lifetime <= timedelta(0):
        raise ValueError("max_assertion_lifetime must be a positive timedelta")
    if assertion_lifetime > max_assertion_lifetime:
        raise ValueError("assertion_lifetime must not exceed max_assertion_lifetime")
    issuer = HMACHostActorAssertionIssuer(
        key_resolver=key_resolver,
        key_id=key_id,
        host_issuer=host_issuer,
        audience=audience,
        lifetime=assertion_lifetime,
        clock=clock,
    )
    verifier = HMACHostActorProofVerifier(
        key_resolver=key_resolver,
        replay_guard=replay_guard,
        expected_issuer=host_issuer,
        expected_audience=audience,
        max_assertion_lifetime=max_assertion_lifetime,
    )
    return TrustedHostActorSecurity(
        issuer=issuer,
        authenticator=TrustedHostActorAuthenticator(verifier),
    )
