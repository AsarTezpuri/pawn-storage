import base64
import json
from datetime import datetime, timedelta, timezone

import pytest

from pawn_storage.persistence import ContentsHTTPError
from pawn_storage.host_auth_github_replay import GitHubContentsAssertionReplayGuard


NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


class ReplayTransport:
    def __init__(self):
        self.files = {}
        self.calls = []

    def request(self, method, url, *, json=None):
        self.calls.append((method, url, json))
        if method != "PUT":
            raise AssertionError("only create-only PUT is expected")
        if url in self.files:
            raise ContentsHTTPError(422, "already exists")
        self.files[url] = json
        return {"content": {"sha": "created-blob-sha"}}


def guard(transport):
    return GitHubContentsAssertionReplayGuard(
        owner="trusted-host", repository="security-state", branch="main",
        root="security/assertion-replays", transport=transport,
    )


def test_github_replay_guard_claims_once_and_uses_hashed_path():
    transport = ReplayTransport()
    replay = guard(transport)
    assert replay.claim_once("assertion-secret-id", NOW + timedelta(minutes=2)) is True
    assert replay.claim_once("assertion-secret-id", NOW + timedelta(minutes=2)) is False
    assert len(transport.calls) == 2
    method, url, payload = transport.calls[0]
    assert method == "PUT"
    assert "assertion-secret-id" not in url
    assert "sha" not in payload
    stored = json.loads(base64.b64decode(payload["content"]))
    assert stored["assertion_id_sha256"] in url
    assert stored["expires_at"] == (NOW + timedelta(minutes=2)).isoformat()


def test_github_replay_guard_fails_closed_on_invalid_claim_and_uncertain_success():
    transport = ReplayTransport()
    replay = guard(transport)
    assert replay.claim_once("", NOW) is False
    assert replay.claim_once("id", datetime(2026, 12, 31)) is False

    class UncertainTransport:
        def request(self, method, url, *, json=None):
            return {}

    uncertain = GitHubContentsAssertionReplayGuard(
        owner="trusted-host", repository="security-state", branch="main",
        root="security/assertion-replays", transport=UncertainTransport(),
    )
    assert uncertain.claim_once("valid-id", NOW) is False


def test_github_replay_guard_propagates_provider_outage_for_fail_closed_auth():
    class Offline:
        def request(self, method, url, *, json=None):
            raise TimeoutError("GitHub unavailable")

    replay = GitHubContentsAssertionReplayGuard(
        owner="trusted-host", repository="security-state", branch="main",
        root="security/assertion-replays", transport=Offline(),
    )
    with pytest.raises(TimeoutError):
        replay.claim_once("valid-id", NOW)


def test_github_replay_guard_rejects_unsafe_root():
    with pytest.raises(ValueError, match="safe repository-relative"):
        GitHubContentsAssertionReplayGuard(
            owner="trusted-host", repository="security-state", branch="main",
            root="../outside", transport=ReplayTransport(),
        )
