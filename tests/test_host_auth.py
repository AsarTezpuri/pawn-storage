from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone

import pytest

from pawn_storage.host_auth import (
    AuthenticatedHostActor,
    HostActorAssertion,
    HostActorAuthenticationError,
    TrustedHostActorAuthenticator,
)
from pawn_storage.project import CreatorIdentity


NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
IDENTITY = CreatorIdentity("https://identity.example", "user-42")


def assertion(**changes):
    values = {
        "assertion_id": "host-assertion-0001",
        "actor_identity": IDENTITY,
        "project_id": "talesmith",
        "issued_at": NOW - timedelta(seconds=5),
        "expires_at": NOW + timedelta(minutes=5),
        "authentication_method": "oidc",
        "proof_reference": "host-proof-verified-0001",
    }
    values.update(changes)
    return HostActorAssertion(**values)


class ProofVerifier:
    def __init__(self, result=True, error=None):
        self.result = result
        self.error = error
        self.calls = 0

    def verify(self, value):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


def test_authenticates_valid_host_assertion_and_binds_project_scope():
    proof = ProofVerifier()
    actor = TrustedHostActorAuthenticator(proof).authenticate(
        assertion(), project_id="talesmith", at=NOW
    )
    assert isinstance(actor, AuthenticatedHostActor)
    assert actor.actor_identity == IDENTITY
    assert actor.project_id == "talesmith"
    assert actor.verification_reference == "host-proof-verified-0001"
    actor.assert_valid_for(project_id="talesmith", at=NOW + timedelta(seconds=1))
    assert proof.calls == 1


def test_missing_or_untyped_assertion_fails_closed_without_calling_verifier():
    proof = ProofVerifier()
    authenticator = TrustedHostActorAuthenticator(proof)
    with pytest.raises(HostActorAuthenticationError, match="structured"):
        authenticator.authenticate(None, project_id="talesmith", at=NOW)
    assert proof.calls == 0


def test_cross_project_assertion_is_rejected():
    proof = ProofVerifier()
    with pytest.raises(HostActorAuthenticationError, match="not scoped"):
        TrustedHostActorAuthenticator(proof).authenticate(
            assertion(project_id="other-project"), project_id="talesmith", at=NOW
        )
    assert proof.calls == 0


@pytest.mark.parametrize(
    "issued_at, expires_at",
    [
        (NOW + timedelta(seconds=1), NOW + timedelta(minutes=1)),
        (NOW - timedelta(minutes=2), NOW),
    ],
)
def test_not_yet_valid_or_expired_assertions_are_rejected(issued_at, expires_at):
    proof = ProofVerifier()
    with pytest.raises(HostActorAuthenticationError, match="not currently valid"):
        TrustedHostActorAuthenticator(proof).authenticate(
            assertion(issued_at=issued_at, expires_at=expires_at),
            project_id="talesmith", at=NOW,
        )
    assert proof.calls == 0


def test_false_or_uncertain_proof_verification_fails_closed():
    for proof in (ProofVerifier(False), ProofVerifier(error=RuntimeError("verifier unavailable"))):
        with pytest.raises(HostActorAuthenticationError, match="proof"):
            TrustedHostActorAuthenticator(proof).authenticate(
                assertion(), project_id="talesmith", at=NOW
            )
        assert proof.calls == 1


def test_authenticated_context_rechecks_scope_and_expiry_at_use_time():
    actor = TrustedHostActorAuthenticator(ProofVerifier()).authenticate(
        assertion(), project_id="talesmith", at=NOW
    )
    with pytest.raises(HostActorAuthenticationError, match="not scoped"):
        actor.assert_valid_for(project_id="other-project", at=NOW)
    with pytest.raises(HostActorAuthenticationError, match="not currently valid"):
        actor.assert_valid_for(project_id="talesmith", at=actor.expires_at)


def test_assertions_and_verified_contexts_are_immutable():
    actor = TrustedHostActorAuthenticator(ProofVerifier()).authenticate(
        assertion(), project_id="talesmith", at=NOW
    )
    with pytest.raises(FrozenInstanceError):
        actor.project_id = "other-project"


from pawn_storage.host_auth_hmac import (
    HMACHostActorProofVerifier,
    sign_host_actor_assertion,
)


HMAC_KEY = b"test-only-key-material-which-is-at-least-32-bytes"


class KeyResolver:
    def get_key(self, key_id):
        return HMAC_KEY if key_id == "host-key-2026-01" else None


class ReplayGuard:
    def __init__(self):
        self.claimed = set()

    def claim_once(self, assertion_id, expires_at):
        if assertion_id in self.claimed:
            return False
        self.claimed.add(assertion_id)
        return True


def signed_assertion(**changes):
    values = {
        "assertion_id": "signed-assertion-0001",
        "actor_identity": IDENTITY,
        "project_id": "talesmith",
        "issued_at": NOW - timedelta(seconds=5),
        "expires_at": NOW + timedelta(minutes=2),
        "authentication_method": "oidc",
        "proof_reference": "audit-trace-0001",
        "host_issuer": "https://trusted-host.example",
        "audience": "pawn-storage",
        "key_id": "host-key-2026-01",
    }
    values.update(changes)
    unsigned = HostActorAssertion(**values)
    values["proof_signature"] = sign_host_actor_assertion(unsigned, HMAC_KEY)
    return HostActorAssertion(**values)


def build_hmac_verifier(replay_guard=None):
    return HMACHostActorProofVerifier(
        key_resolver=KeyResolver(),
        replay_guard=replay_guard or ReplayGuard(),
        expected_issuer="https://trusted-host.example",
        expected_audience="pawn-storage",
    )


def test_hmac_verifier_accepts_valid_signature_and_claims_assertion_once():
    guard = ReplayGuard()
    verifier = build_hmac_verifier(guard)
    signed = signed_assertion()
    assert verifier.verify(signed) is True
    assert verifier.verify(signed) is False


@pytest.mark.parametrize("claim", ["host_issuer", "audience", "project_id", "key_id", "proof_reference"])
def test_hmac_verifier_rejects_tampered_signed_claims(claim):
    signed = signed_assertion()
    changes = {
        "host_issuer": "https://attacker.example",
        "audience": "other-service",
        "project_id": "other-project",
        "key_id": "unknown-key",
        "proof_reference": "forged-audit-reference",
    }
    changed = HostActorAssertion(
        assertion_id=signed.assertion_id,
        actor_identity=signed.actor_identity,
        project_id=changes.get("project_id", signed.project_id),
        issued_at=signed.issued_at,
        expires_at=signed.expires_at,
        authentication_method=signed.authentication_method,
        proof_reference=changes.get("proof_reference", signed.proof_reference),
        host_issuer=changes.get("host_issuer", signed.host_issuer),
        audience=changes.get("audience", signed.audience),
        key_id=changes.get("key_id", signed.key_id),
        proof_signature=signed.proof_signature,
    )
    assert build_hmac_verifier().verify(changed) is False


def test_hmac_verifier_rejects_changed_actor_and_expiry():
    signed = signed_assertion()
    changed_actor = HostActorAssertion(
        assertion_id=signed.assertion_id,
        actor_identity=CreatorIdentity(IDENTITY.issuer, "attacker"),
        project_id=signed.project_id,
        issued_at=signed.issued_at,
        expires_at=signed.expires_at,
        authentication_method=signed.authentication_method,
        proof_reference=signed.proof_reference,
        host_issuer=signed.host_issuer,
        audience=signed.audience,
        key_id=signed.key_id,
        proof_signature=signed.proof_signature,
    )
    assert build_hmac_verifier().verify(changed_actor) is False
    long_lived = signed_assertion(
        issued_at=NOW - timedelta(minutes=10),
        expires_at=NOW + timedelta(minutes=1),
    )
    assert build_hmac_verifier().verify(long_lived) is False


def test_hmac_verifier_rejects_wrong_audience_and_short_keys():
    with pytest.raises(ValueError, match="expected_audience"):
        HMACHostActorProofVerifier(
            key_resolver=KeyResolver(), replay_guard=ReplayGuard(),
            expected_issuer="issuer", expected_audience="",
        )
    signed = signed_assertion()
    verifier = HMACHostActorProofVerifier(
        key_resolver=type("ShortKey", (), {"get_key": lambda self, key_id: b"short"})(),
        replay_guard=ReplayGuard(), expected_issuer="https://trusted-host.example",
        expected_audience="pawn-storage",
    )
    assert verifier.verify(signed) is False
    with pytest.raises(ValueError, match="32 bytes"):
        sign_host_actor_assertion(signed, b"short")



from pawn_storage.host_auth_key_provider import CallbackHostAssertionKeyResolver


def test_callback_key_resolver_fetches_fresh_secret_on_every_lookup():
    active = {"key-v1": b"a" * 32}
    calls = []

    def lookup(key_id):
        calls.append(key_id)
        return active.get(key_id)

    resolver = CallbackHostAssertionKeyResolver(lookup)
    assert resolver.get_key("key-v1") == b"a" * 32
    active["key-v1"] = b"b" * 32
    active["key-v2"] = b"c" * 32
    assert resolver.get_key("key-v1") == b"b" * 32
    assert resolver.get_key("key-v2") == b"c" * 32
    del active["key-v1"]
    assert resolver.get_key("key-v1") is None
    assert calls == ["key-v1", "key-v1", "key-v2", "key-v1"]


def test_callback_key_resolver_fails_closed_for_missing_short_or_failed_secrets():
    resolver = CallbackHostAssertionKeyResolver(
        lambda key_id: {"missing": None, "short": b"tiny"}.get(key_id)
    )
    assert resolver.get_key("missing") is None
    assert resolver.get_key("short") is None
    assert resolver.get_key("") is None
    assert resolver.get_key("unknown") is None

    def unavailable(_key_id):
        raise RuntimeError("secret manager unavailable")

    assert CallbackHostAssertionKeyResolver(unavailable).get_key("key-v1") is None


def test_callback_key_resolver_requires_a_callable():
    with pytest.raises(ValueError, match="callable"):
        CallbackHostAssertionKeyResolver(None)



from pawn_storage.host_auth_issuer import (
    HMACHostActorAssertionIssuer,
    HostActorAssertionIssuanceError,
)


def test_hmac_issuer_creates_short_lived_assertion_accepted_by_verifier():
    from pawn_storage.host_auth_hmac import HMACHostActorProofVerifier

    keys = {"issuer-key-v1": HMAC_KEY}
    resolver = type("Resolver", (), {"get_key": lambda self, key_id: keys.get(key_id)})()
    issuer = HMACHostActorAssertionIssuer(
        key_resolver=resolver,
        key_id="issuer-key-v1",
        host_issuer="https://trusted-host.example",
        audience="pawn-storage",
        lifetime=timedelta(minutes=2),
        clock=lambda: NOW,
    )
    issued = issuer.issue(
        actor_identity=IDENTITY,
        project_id="talesmith",
        authentication_method="oidc",
    )
    assert issued.issued_at == NOW
    assert issued.expires_at == NOW + timedelta(minutes=2)
    assert issued.actor_identity == IDENTITY
    assert HMACHostActorProofVerifier(
        key_resolver=resolver,
        replay_guard=ReplayGuard(),
        expected_issuer="https://trusted-host.example",
        expected_audience="pawn-storage",
    ).verify(issued) is True


def test_hmac_issuer_rejects_unverified_identity_and_missing_or_revoked_key():
    resolver = type("Resolver", (), {"get_key": lambda self, key_id: None})()
    issuer = HMACHostActorAssertionIssuer(
        key_resolver=resolver,
        key_id="revoked-key",
        host_issuer="https://trusted-host.example",
        audience="pawn-storage",
        clock=lambda: NOW,
    )
    with pytest.raises(HostActorAssertionIssuanceError, match="CreatorIdentity"):
        issuer.issue(actor_identity="user-42", project_id="talesmith", authentication_method="oidc")
    with pytest.raises(HostActorAssertionIssuanceError, match="signing key"):
        issuer.issue(actor_identity=IDENTITY, project_id="talesmith", authentication_method="oidc")


def test_hmac_issuer_rejects_long_lifetime_and_naive_clock():
    resolver = type("Resolver", (), {"get_key": lambda self, key_id: HMAC_KEY})()
    with pytest.raises(ValueError, match="five minutes"):
        HMACHostActorAssertionIssuer(
            key_resolver=resolver, key_id="key-v1",
            host_issuer="issuer", audience="pawn-storage",
            lifetime=timedelta(minutes=6),
        )
    issuer = HMACHostActorAssertionIssuer(
        key_resolver=resolver, key_id="key-v1",
        host_issuer="issuer", audience="pawn-storage",
        clock=lambda: datetime(2026, 12, 29, 12, 0),
    )
    with pytest.raises(HostActorAssertionIssuanceError, match="timezone-aware"):
        issuer.issue(actor_identity=IDENTITY, project_id="talesmith", authentication_method="oidc")



from pawn_storage.host_auth_security import (
    TrustedHostActorSecurity,
    build_trusted_host_actor_security,
)


def test_security_factory_builds_matched_issuer_and_single_use_authenticator():
    keys = {"factory-key": HMAC_KEY}
    resolver = type("Resolver", (), {"get_key": lambda self, key_id: keys.get(key_id)})()
    guard = ReplayGuard()
    security = build_trusted_host_actor_security(
        key_resolver=resolver,
        replay_guard=guard,
        key_id="factory-key",
        host_issuer="https://trusted-host.example",
        audience="pawn-storage",
        assertion_lifetime=timedelta(minutes=1),
        max_assertion_lifetime=timedelta(minutes=2),
        clock=lambda: NOW,
    )
    assert isinstance(security, TrustedHostActorSecurity)
    assertion_value = security.issuer.issue(
        actor_identity=IDENTITY,
        project_id="talesmith",
        authentication_method="oidc",
    )
    authenticated = security.authenticator.authenticate(
        assertion_value, project_id="talesmith", at=NOW
    )
    assert authenticated.actor_identity == IDENTITY
    with pytest.raises(HostActorAuthenticationError, match="proof"):
        security.authenticator.authenticate(assertion_value, project_id="talesmith", at=NOW)


def test_security_factory_rejects_issuer_lifetime_longer_than_verifier_policy():
    resolver = type("Resolver", (), {"get_key": lambda self, key_id: HMAC_KEY})()
    with pytest.raises(ValueError, match="must not exceed"):
        build_trusted_host_actor_security(
            key_resolver=resolver,
            replay_guard=ReplayGuard(),
            key_id="factory-key",
            host_issuer="issuer",
            audience="pawn-storage",
            assertion_lifetime=timedelta(minutes=3),
            max_assertion_lifetime=timedelta(minutes=2),
        )



def test_deployment_key_rotation_accepts_overlap_then_revokes_old_key():
    keys = {"host-key-v1": b"v" * 32}
    resolver = CallbackHostAssertionKeyResolver(lambda key_id: keys.get(key_id))
    replay_guard = ReplayGuard()

    def issuer(key_id):
        return HMACHostActorAssertionIssuer(
            key_resolver=resolver,
            key_id=key_id,
            host_issuer="https://trusted-host.example",
            audience="pawn-storage",
            lifetime=timedelta(minutes=2),
            clock=lambda: NOW,
        )

    verifier = HMACHostActorProofVerifier(
        key_resolver=resolver,
        replay_guard=replay_guard,
        expected_issuer="https://trusted-host.example",
        expected_audience="pawn-storage",
    )

    old_key_assertion_during_overlap = issuer("host-key-v1").issue(
        actor_identity=IDENTITY, project_id="talesmith", authentication_method="oidc"
    )
    assert verifier.verify(old_key_assertion_during_overlap) is True

    keys["host-key-v2"] = b"w" * 32
    new_key_assertion = issuer("host-key-v2").issue(
        actor_identity=IDENTITY, project_id="talesmith", authentication_method="oidc"
    )
    assert verifier.verify(new_key_assertion) is True

    old_key_assertion_after_revocation = issuer("host-key-v1").issue(
        actor_identity=IDENTITY, project_id="talesmith", authentication_method="oidc"
    )
    del keys["host-key-v1"]
    assert verifier.verify(old_key_assertion_after_revocation) is False

    with pytest.raises(HostActorAssertionIssuanceError, match="signing key"):
        issuer("host-key-v1").issue(
            actor_identity=IDENTITY, project_id="talesmith", authentication_method="oidc"
        )



def test_hmac_authentication_fails_closed_when_key_store_or_replay_store_is_unavailable():
    class BrokenKeyResolver:
        def get_key(self, key_id):
            raise TimeoutError("secret manager unavailable")

    class BrokenReplayGuard:
        def claim_once(self, assertion_id, expires_at):
            raise TimeoutError("replay store unavailable")

    for resolver, replay in (
        (BrokenKeyResolver(), ReplayGuard()),
        (KeyResolver(), BrokenReplayGuard()),
    ):
        verifier = HMACHostActorProofVerifier(
            key_resolver=resolver,
            replay_guard=replay,
            expected_issuer="https://trusted-host.example",
            expected_audience="pawn-storage",
        )
        with pytest.raises(HostActorAuthenticationError, match="proof verification failed"):
            TrustedHostActorAuthenticator(verifier).authenticate(
                signed_assertion(), project_id="talesmith", at=NOW
            )
