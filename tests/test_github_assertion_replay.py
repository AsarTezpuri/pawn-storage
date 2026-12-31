import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from pawn_storage import GitHubContentsHostAssertionReplayGuard
from pawn_storage.persistence import ContentsHTTPError


NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


class FakeTransport:
    def __init__(self, response=None, error=None):
        self.response = response if response is not None else {"content": {"sha": "created-blob-sha"}}
        self.error = error
        self.calls = []

    def request(self, method, url, *, json=None):
        self.calls.append((method, url, json))
        if self.error is not None:
            raise self.error
        return self.response


def build_guard(transport, **overrides):
    values = {
        "owner": "trusted-host",
        "repository": "auth-state",
        "branch": "main",
        "transport": transport,
    }
    values.update(overrides)
    return GitHubContentsHostAssertionReplayGuard(**values)


def test_claim_once_creates_hashed_create_only_marker_with_expiry():
    transport = FakeTransport()
    guard = build_guard(transport)
    expires_at = NOW + timedelta(minutes=2)

    assert guard.claim_once("assertion-secret-id", expires_at) is True

    method, url, payload = transport.calls[0]
    digest = hashlib.sha256(b"assertion-secret-id").hexdigest()
    assert method == "PUT"
    assert url == (
        "https://api.github.com/repos/trusted-host/auth-state/"
        f"contents/auth/replay/{digest[:2]}/{digest}.json"
    )
    assert "assertion-secret-id" not in url
    assert payload["branch"] == "main"
    assert "sha" not in payload
    document = json.loads(base64.b64decode(payload["content"]))
    assert document == {
        "schema_version": 1,
        "assertion_id": "assertion-secret-id",
        "expires_at": expires_at.isoformat(),
    }


@pytest.mark.parametrize("status", [409, 422])
def test_existing_replay_claim_is_rejected_without_retry(status):
    transport = FakeTransport(error=ContentsHTTPError(status, "already exists"))
    guard = build_guard(transport)

    assert guard.claim_once("already-used", NOW + timedelta(minutes=1)) is False
    assert len(transport.calls) == 1


def test_ambiguous_transport_failure_is_propagated_and_never_retried():
    transport = FakeTransport(error=TimeoutError("acknowledgement lost"))
    guard = build_guard(transport)

    with pytest.raises(TimeoutError, match="acknowledgement lost"):
        guard.claim_once("possibly-used", NOW + timedelta(minutes=1))

    assert len(transport.calls) == 1


@pytest.mark.parametrize("response", [{}, {"content": {}}, {"content": {"sha": ""}}])
def test_missing_create_acknowledgement_fails_closed(response):
    transport = FakeTransport(response=response)
    guard = build_guard(transport)

    with pytest.raises(RuntimeError, match="omitted its created blob SHA"):
        guard.claim_once("uncertain-claim", NOW + timedelta(minutes=1))

    assert len(transport.calls) == 1


def test_claim_requires_timezone_aware_expiry():
    transport = FakeTransport()
    guard = build_guard(transport)

    with pytest.raises(ValueError, match="timezone-aware"):
        guard.claim_once("bad-expiry", datetime(2026, 12, 31, 13, 0))

    assert transport.calls == []


def test_claim_path_rejects_empty_or_oversized_assertion_ids():
    guard = build_guard(FakeTransport())

    with pytest.raises(ValueError, match="assertion_id"):
        guard.claim_path(" ")
    with pytest.raises(ValueError, match="assertion_id"):
        guard.claim_path("x" * 1025)



def test_concurrent_claims_for_same_assertion_have_exactly_one_winner():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock

    class AtomicCreateOnlyTransport:
        def __init__(self):
            self.barrier = Barrier(2)
            self.lock = Lock()
            self.claimed_paths = set()
            self.calls = []

        def request(self, method, url, *, json=None):
            self.barrier.wait(timeout=5)
            with self.lock:
                self.calls.append((method, url, json))
                if url in self.claimed_paths:
                    raise ContentsHTTPError(422, "already exists")
                self.claimed_paths.add(url)
                return {"content": {"sha": "created-blob-sha"}}

    transport = AtomicCreateOnlyTransport()
    guard = build_guard(transport)
    expires_at = NOW + timedelta(minutes=1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _: guard.claim_once("racing-assertion", expires_at), range(2)
        ))

    assert sorted(results) == [False, True]
    assert len(transport.calls) == 2
    assert len(transport.claimed_paths) == 1
    assert transport.calls[0][1] == transport.calls[1][1]
