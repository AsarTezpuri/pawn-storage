from datetime import datetime, timedelta, timezone
import pytest
from pawn_storage.host_auth import HostActorAuthenticationError
from pawn_storage.host_auth_boundary import TrustedHostActorAssertionBoundary
from pawn_storage.host_auth_github_factory import build_github_trusted_host_actor_boundary
from pawn_storage.host_auth_key_provider import CallbackHostAssertionKeyResolver
from pawn_storage.host_auth_security import build_trusted_host_actor_security
from pawn_storage.host_identity import CallbackHostSessionValidator, HostSessionIdentity, HostSessionValidationError
from pawn_storage.persistence import ContentsHTTPError
from pawn_storage.project import CreatorIdentity

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
IDENTITY = CreatorIdentity("https://idp.example", "subject-123")

class AtomicReplayTransport:
    def __init__(self):
        self.paths = set()
    def request(self, method, url, *, json=None):
        assert method == "PUT"
        if url in self.paths:
            raise ContentsHTTPError(422, "already exists")
        self.paths.add(url)
        return {"content": {"sha": "marker-blob-sha"}}

def test_callback_session_validator_accepts_only_typed_verified_identity():
    validator = CallbackHostSessionValidator(
        lambda session: HostSessionIdentity(IDENTITY, "oidc") if session == "valid-session" else None
    )
    assert validator.validate_session("valid-session") == HostSessionIdentity(IDENTITY, "oidc")
    with pytest.raises(HostSessionValidationError, match="did not return"):
        validator.validate_session("unverified-session")
    with pytest.raises(HostSessionValidationError, match="required"):
        validator.validate_session(None)

def test_callback_session_validator_wraps_provider_failure_and_never_falls_back():
    validator = CallbackHostSessionValidator(lambda session: (_ for _ in ()).throw(RuntimeError("idp unavailable")))
    with pytest.raises(HostSessionValidationError, match="validation failed"):
        validator.validate_session("session-cookie")

def test_boundary_issues_assertion_only_after_session_validation():
    validator = CallbackHostSessionValidator(lambda session: HostSessionIdentity(IDENTITY, "oidc"))
    keys = {"key-v1": b"k" * 32}
    security = build_trusted_host_actor_security(
        key_resolver=CallbackHostAssertionKeyResolver(lambda key_id: keys.get(key_id)),
        replay_guard=type("Guard", (), {"claim_once": lambda self, assertion_id, expires_at: True})(),
        key_id="key-v1", host_issuer="https://host.example", audience="pawn-storage",
        clock=lambda: NOW,
    )
    boundary = TrustedHostActorAssertionBoundary(session_validator=validator, security=security)
    assertion = boundary.issue_assertion("opaque-session", project_id="project-a")
    assert assertion.actor_identity == IDENTITY
    assert assertion.authentication_method == "oidc"
    assert assertion.project_id == "project-a"

def test_github_boundary_composes_live_secret_lookup_and_durable_replay():
    keys = {"key-v1": b"a" * 32}
    transport = AtomicReplayTransport()
    validator = CallbackHostSessionValidator(
        lambda session: HostSessionIdentity(IDENTITY, "oidc") if session == "session" else None
    )
    boundary = build_github_trusted_host_actor_boundary(
        session_validator=validator, owner="trusted-host", repository="security-state",
        branch="main", transport=transport, secret_lookup=lambda key_id: keys.get(key_id),
        key_id="key-v1", host_issuer="https://trusted-host.example",
        audience="pawn-storage", assertion_lifetime=timedelta(minutes=2),
        clock=lambda: NOW,
    )
    assertion = boundary.issue_assertion("session", project_id="project-a")
    authenticated = boundary.security.authenticator.authenticate(assertion, project_id="project-a", at=NOW)
    assert authenticated.actor_identity == IDENTITY
    with pytest.raises(HostActorAuthenticationError, match="proof"):
        boundary.security.authenticator.authenticate(assertion, project_id="project-a", at=NOW)
    assert len(transport.paths) == 1

def test_github_boundary_reads_rotated_secret_without_rebuilding_resolver():
    keys = {"key-v1": b"a" * 32}
    resolver = CallbackHostAssertionKeyResolver(lambda key_id: keys.get(key_id))
    assert resolver.get_key("key-v1") == b"a" * 32
    keys["key-v1"] = b"b" * 32
    keys["key-v2"] = b"c" * 32
    assert resolver.get_key("key-v1") == b"b" * 32
    assert resolver.get_key("key-v2") == b"c" * 32
    del keys["key-v1"]
    assert resolver.get_key("key-v1") is None

def test_github_boundary_rejects_missing_secret_and_invalid_session_fail_closed():
    transport = AtomicReplayTransport()
    validator = CallbackHostSessionValidator(
        lambda session: HostSessionIdentity(IDENTITY, "oidc") if session == "valid-session" else None
    )
    boundary = build_github_trusted_host_actor_boundary(
        session_validator=validator, owner="trusted-host", repository="security-state",
        branch="main", transport=transport, secret_lookup=lambda key_id: None,
        key_id="revoked-key", host_issuer="issuer", audience="pawn-storage",
        clock=lambda: NOW,
    )
    with pytest.raises(HostSessionValidationError):
        boundary.issue_assertion("bad-session", project_id="project-a")
    with pytest.raises(Exception, match="signing key"):
        boundary.issue_assertion("valid-session", project_id="project-a")
    assert transport.paths == set()



@pytest.mark.parametrize("empty_session", [None, "", "   ", b"", b"   "])
def test_callback_session_validator_rejects_empty_session_before_provider_call(empty_session):
    calls = []
    validator = CallbackHostSessionValidator(
        lambda session: calls.append(session) or HostSessionIdentity(IDENTITY, "oidc")
    )
    with pytest.raises(HostSessionValidationError, match="non-empty"):
        validator.validate_session(empty_session)
    assert calls == []


def test_assertion_boundary_rejects_untyped_custom_validator_result_before_signing():
    class UntypedValidator:
        def validate_session(self, session):
            return type("UntrustedResult", (), {
                "identity": IDENTITY,
                "authentication_method": "oidc",
            })()

    calls = []
    security = build_trusted_host_actor_security(
        key_resolver=CallbackHostAssertionKeyResolver(
            lambda key_id: calls.append(key_id) or b"k" * 32
        ),
        replay_guard=type("Guard", (), {
            "claim_once": lambda self, assertion_id, expires_at: True
        })(),
        key_id="key-v1", host_issuer="https://host.example",
        audience="pawn-storage", clock=lambda: NOW,
    )
    boundary = TrustedHostActorAssertionBoundary(
        session_validator=UntypedValidator(), security=security
    )
    with pytest.raises(HostSessionValidationError, match="did not return"):
        boundary.issue_assertion("opaque-session", project_id="project-a")
    assert calls == []
