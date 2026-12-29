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
