from datetime import datetime, timezone

import pytest

from pawn_storage.audit import (
    AuditEvent, AuditEventConflictError, GitHubContentsAuditEventStore,
)
from pawn_storage.persistence import ContentsHTTPError


def make_event(**overrides):
    values = dict(
        event_id="evt-000001",
        project_id="talesmith",
        event_type="asset.lifecycle.trash",
        occurred_at=datetime(2026, 12, 29, 12, tzinfo=timezone.utc),
        actor_id="creator-1",
        operation_id="op-1",
        outcome="verified",
        summary="Asset moved to Trash after dependency check.",
        evidence_references=("receipt-1",),
    )
    values.update(overrides)
    return AuditEvent(**values)


def test_event_serialization_is_stable_and_utc():
    event = make_event()
    assert event.to_dict()["occurred_at"] == "2026-12-29T12:00:00+00:00"
    assert event.to_json() == event.to_json()


@pytest.mark.parametrize("changes", [
    {"event_id": "bad"},
    {"project_id": "Not Canonical"},
    {"occurred_at": datetime(2026, 12, 29)},
    {"evidence_references": ("same", "same")},
    {"schema_version": True},
])
def test_event_rejects_invalid_identity_or_metadata(changes):
    with pytest.raises(ValueError):
        make_event(**changes)


class FakeTransport:
    def __init__(self, *, ambiguous=False):
        self.saved = None
        self.ambiguous = ambiguous

    def request(self, method, url, *, json=None):
        import base64
        if method == "PUT":
            if self.saved is not None:
                raise ContentsHTTPError(422)
            raw = base64.b64decode(json["content"])
            self.saved = (raw, "blob-sha")
            if self.ambiguous:
                raise RuntimeError("connection dropped after remote commit")
            return {"content": {"sha": "blob-sha"}}
        if method == "GET" and self.saved:
            raw, sha = self.saved
            return {"content": base64.b64encode(raw).decode(), "sha": sha}
        raise ContentsHTTPError(404)


def make_store(transport):
    return GitHubContentsAuditEventStore(
        owner="codistic-pawn", repository="TS-assets", branch="main", transport=transport
    )


def test_append_is_idempotent_for_identical_event():
    transport = FakeTransport()
    store = make_store(transport)
    event = make_event()
    first = store.append(event)
    second = store.append(event)
    assert first == second
    assert store.event_path(event) == "audit/2026/12/evt-000001.json"


def test_append_rejects_event_id_collision():
    store = make_store(FakeTransport())
    store.append(make_event())
    with pytest.raises(AuditEventConflictError):
        store.append(make_event(summary="Different event body"))


def test_append_reconciles_ambiguous_remote_commit():
    store = make_store(FakeTransport(ambiguous=True))
    stored = store.append(make_event())
    assert stored.blob_sha == "blob-sha"
