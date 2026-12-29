from datetime import datetime, timezone

import pytest

from pawn_storage.operation_envelope import (
    GitHubContentsOperationEnvelopeStore, OperationEnvelope, OperationStatus,
)
from pawn_storage.persistence import ContentsHTTPError, RegistrationConflictError


STAMP = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)


def envelope():
    return OperationEnvelope(
        operation_id="operation-0001", project_id="talesmith",
        operation_type="asset-upload", actor_id="creator-1",
        created_at=STAMP, updated_at=STAMP,
    )


def test_envelope_advances_only_one_verified_checkpoint():
    item = envelope()
    remote = item.advance(OperationStatus.REMOTE_STARTED, at=STAMP, evidence_reference="intent-1")
    verified = remote.advance(OperationStatus.REMOTE_VERIFIED, at=STAMP, evidence_reference="remote-1")
    assert verified.revision == 3
    assert OperationEnvelope.from_json(verified.to_json()) == verified
    with pytest.raises(ValueError, match="exactly one"):
        item.advance(OperationStatus.REGISTRY_COMMITTED, at=STAMP, evidence_reference="registry-1")


def test_reconciliation_requires_explicit_evidence_and_cannot_skip_to_unknown():
    item = envelope().require_reconciliation(at=STAMP, evidence_reference="uncertain-1")
    with pytest.raises(ValueError, match="evidence"):
        item.reconcile(OperationStatus.REMOTE_VERIFIED, at=STAMP, evidence_reference="")
    resolved = item.reconcile(
        OperationStatus.REMOTE_VERIFIED, at=STAMP, evidence_reference="verified-remote-1"
    )
    assert resolved.status is OperationStatus.REMOTE_VERIFIED
    assert resolved.revision == 3


def test_completed_operation_cannot_be_flagged_for_reconciliation():
    item = envelope()
    for status, evidence in [
        (OperationStatus.REMOTE_STARTED, "e1"),
        (OperationStatus.REMOTE_VERIFIED, "e2"),
        (OperationStatus.REGISTRY_COMMITTED, "e3"),
        (OperationStatus.AUDIT_COMMITTED, "e4"),
    ]:
        item = item.advance(status, at=STAMP, evidence_reference=evidence)
    with pytest.raises(ValueError):
        item.require_reconciliation(at=STAMP, evidence_reference="e5")


class FakeTransport:
    def __init__(self, ambiguous=False):
        self.saved = None
        self.ambiguous = ambiguous

    def request(self, method, url, *, json=None):
        import base64
        if method == "PUT":
            if self.saved is not None:
                if "sha" not in json:
                    raise ContentsHTTPError(422)
                if json["sha"] != self.saved[1]:
                    raise ContentsHTTPError(409)
            raw = base64.b64decode(json["content"])
            self.saved = (raw, "blob-sha-" + str(len(raw)))
            if self.ambiguous:
                raise RuntimeError("connection dropped after remote commit")
            return {"content": {"sha": "blob-sha"}}
        if method == "GET" and self.saved:
            raw, sha = self.saved
            return {
                "content": base64.b64encode(raw).decode(),
                "encoding": "base64", "sha": sha,
            }
        raise ContentsHTTPError(404)


def test_store_recovers_ambiguous_create_and_uses_compare_and_swap():
    transport = FakeTransport(ambiguous=True)
    store = GitHubContentsOperationEnvelopeStore(
        owner="codistic-pawn", repository="TS-assets", branch="main", transport=transport
    )
    first = store.create(envelope(), message="Prepare operation")
    assert first.blob_sha.startswith("blob-sha-")
    next_envelope = first.envelope.advance(
        OperationStatus.REMOTE_STARTED, at=STAMP, evidence_reference="intent-1"
    )
    updated = store.update(next_envelope, expected_sha=first.blob_sha, message="Start remote operation")
    assert updated.envelope == next_envelope
    with pytest.raises(RegistrationConflictError):
        store.update(
            next_envelope.advance(OperationStatus.REMOTE_VERIFIED, at=STAMP, evidence_reference="remote-1"),
            expected_sha="stale-sha", message="Stale update",
        )
