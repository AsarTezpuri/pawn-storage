"""Deployment composition for host identity, HMAC keys and durable replay."""
from __future__ import annotations
from datetime import datetime, timedelta
from typing import Callable
from .github_assertion_replay import GitHubContentsHostAssertionReplayGuard
from .host_auth_boundary import TrustedHostActorAssertionBoundary
from .host_auth_key_provider import CallbackHostAssertionKeyResolver
from .host_auth_security import build_trusted_host_actor_security
from .host_identity import HostSessionValidator
from .persistence import ContentsTransport

def build_github_trusted_host_actor_boundary(
    *, session_validator: HostSessionValidator, owner: str, repository: str,
    branch: str, transport: ContentsTransport,
    secret_lookup: Callable[[str], bytes | None], key_id: str,
    host_issuer: str, audience: str,
    assertion_lifetime: timedelta = timedelta(minutes=2),
    max_assertion_lifetime: timedelta = timedelta(minutes=5),
    clock: Callable[[], datetime] | None = None,
    replay_root: str = "auth/replay",
) -> TrustedHostActorAssertionBoundary:
    """Build a fail-closed boundary using secret management and durable GitHub replay.

    secret_lookup must read deployment-owned secret management on every call.
    transport must be authenticated and scoped to a dedicated security-state
    repository; do not reuse a project asset repository token. The session
    validator must verify the real provider session. This factory never
    interprets untrusted request identity claims.
    """
    if not callable(secret_lookup):
        raise ValueError("secret_lookup must be a secret-manager lookup callback")
    resolver = CallbackHostAssertionKeyResolver(secret_lookup)
    replay_guard = GitHubContentsHostAssertionReplayGuard(
        owner=owner, repository=repository, branch=branch,
        transport=transport, root=replay_root,
    )
    security = build_trusted_host_actor_security(
        key_resolver=resolver, replay_guard=replay_guard, key_id=key_id,
        host_issuer=host_issuer, audience=audience,
        assertion_lifetime=assertion_lifetime,
        max_assertion_lifetime=max_assertion_lifetime, clock=clock,
    )
    return TrustedHostActorAssertionBoundary(
        session_validator=session_validator, security=security,
    )
