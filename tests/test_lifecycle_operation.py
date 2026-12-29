from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib

import pytest

from pawn_storage.audit import AuditEvent, StoredAuditEvent
from pawn_storage.binary_store import (
    BinaryObjectAbsenceEvidence, BinaryObjectEvidence, BinaryObjectNotFoundError,
)
from pawn_storage.host_auth import AuthenticatedHostActor
from pawn_storage.lifecycle_objects import LifecycleObjectExecutor
from pawn_storage.lifecycle_operation import (
    LifecycleOperationConflictError, LifecycleOperationCoordinator,
    LifecycleOperationReconciliationRequiredError,
)
from pawn_storage.mutation_queue import ProjectMutationQueue
from pawn_storage.operation_envelope import (
    OperationEnvelope, OperationStatus, StoredOperationEnvelope,
)
from pawn_storage.persistence import RegistrationConflictError
from pawn_storage.project import CreatorIdentity
from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DependencyReference, DuplicateMetadata,
)


NOW = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
IDENTITY = CreatorIdentity("https://identity.example", "actor-42")
ACTOR = AuthenticatedHostActor(
    actor_identity=IDENTITY, project_id="talesmith",
    authenticated_at=NOW - timedelta(minutes=1),
    expires_at=NOW + timedelta(minutes=10),
    authentication_method="test-host", verification_reference="verified-assertion-1",
)


def make_record(**changes):
    data = dict(
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001", project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"), purpose_code="bg",
        file_type_code="img", original_filename="scene.webp",
        stored_filename="scene.webp", mime_type="image/webp", extension=".webp",
        size_bytes=4, sha256=hashlib.sha256(b"data").hexdigest(),
        uploaded_at=NOW, upload_date_local=date(2026, 12, 29),
        repository_path="assets/scene.webp", preview_path="previews/scene.webp",
        preview_size_bytes=3, preview_sha256=hashlib.sha256(b"prv").hexdigest(),
        status=AssetStatus.ACTIVE, operation_id="upload-op-0001",
        created_at=NOW, updated_at=NOW, revision=1,
        duplicate=DuplicateMetadata(),
        dependencies=(DependencyReference("informational", "scene-note"),),
    )
    data.update(changes)
    return AssetRecord(**data)


class MemoryRecordStore:
    def __init__(self, record):
        self.record, self.sha = record, "record-sha-1"

    def load(self):
        if self.record is None:
            return None
        return type("Stored", (), {"record": self.record, "blob_sha": self.sha})()

    def update(self, record, *, expected_sha, message):
        if expected_sha != self.sha:
            raise RegistrationConflictError("stale registry SHA")
        self.record = record
        self.sha = "record-sha-2"
        return self.sha


class MemoryEnvelopeStore:
    def __init__(self):
        self.items = {}

    def load(self, operation_id):
        return self.items.get(operation_id)

    def create(self, envelope, *, message):
        if envelope.operation_id in self.items:
            raise RegistrationConflictError("operation exists")
        stored = StoredOperationEnvelope(envelope, "env-sha-1")
        self.items[envelope.operation_id] = stored
        return stored

    def update(self, envelope, *, expected_sha, message):
        old = self.items[envelope.operation_id]
        if old.blob_sha != expected_sha:
            raise RegistrationConflictError("stale envelope SHA")
        stored = StoredOperationEnvelope(envelope, f"env-sha-{envelope.revision}")
        self.items[envelope.operation_id] = stored
        return stored


class MemoryBinaryBackend:
    provider_id = "fake:assets@main"

    def __init__(self, values, fail_create_path=None):
        self.values = dict(values)
        self.fail_create_path = fail_create_path

    def inspect(self, path):
        if path not in self.values:
            raise BinaryObjectNotFoundError(path)
        content = self.values[path]
        return BinaryObjectEvidence(
            path, len(content), hashlib.sha256(content).hexdigest(),
            hashlib.sha1(content).hexdigest(),
        )

    def read(self, path):
        if path not in self.values:
            raise BinaryObjectNotFoundError(path)
        return self.values[path]

    def create(self, path, content, *, message):
        if path == self.fail_create_path:
            raise RuntimeError("simulated create uncertainty")
        self.values[path] = content
        return self.inspect(path)

    def delete(self, path, *, expected_sha256, message):
        current = self.inspect(path)
        if current.sha256 != expected_sha256:
            raise RuntimeError("hash mismatch")
        del self.values[path]
        return current

    def verify_absent(self, path, *, role, verified_at=None):
        if path in self.values:
            raise RuntimeError("object still present")
        return BinaryObjectAbsenceEvidence(
            role=role, provider_id=self.provider_id, path=path,
            result="absent_verified", verification_method="fake-exact-absence",
            verified_at=verified_at or NOW, provider_response_reference=f"fake-404-{role}",
        )


class MemoryAuditStore:
    def __init__(self):
        self.events = {}

    def append(self, event, *, message="Append audit event"):
        old = self.events.get(event.event_id)
        if old is not None and old.event.to_json() != event.to_json():
            raise RuntimeError("audit ID conflict")
        stored = old or StoredAuditEvent(event, "audit-sha-1")
        self.events[event.event_id] = stored
        return stored


def make_service(*, fail_create_path=None):
    record = make_record()
    records = MemoryRecordStore(record)
    backend = MemoryBinaryBackend(
        {"assets/scene.webp": b"data", "previews/scene.webp": b"prv"},
        fail_create_path=fail_create_path,
    )
    envelopes, audit, queue = MemoryEnvelopeStore(), MemoryAuditStore(), ProjectMutationQueue()
    service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue,
        dependency_graph_loader=lambda: [records.record],
        clock=lambda: NOW,
        destination_path_resolver=lambda record, target, role: (
            f"trash/{role}/{record.asset_id}" if target is AssetStatus.TRASH
            else f"assets/restored/{role}/{record.asset_id}"
        ),
    )
    return service, records, backend, envelopes, audit, queue


def run(service, **overrides):
    args = dict(
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
        target=AssetStatus.TRASH, operation_id="lifecycle-op-0001",
        expected_asset_revision=1, reason="archive unused asset",
        actor=ACTOR, at=NOW + timedelta(seconds=1),
    )
    args.update(overrides)
    return service.execute(**args)


def test_full_trash_flow_persists_checkpoints_and_commits_audit():
    service, records, backend, envelopes, audit, queue = make_service()
    result = run(service)
    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert result.record.status is AssetStatus.TRASH
    assert result.record.repository_path.startswith("trash/original/")
    assert result.record.preview_path.startswith("trash/preview/")
    assert "assets/scene.webp" not in backend.values
    assert "previews/scene.webp" not in backend.values
    envelope = envelopes.load("lifecycle-op-0001").envelope
    assert envelope.status is OperationStatus.AUDIT_COMMITTED
    assert envelope.revision >= 5
    assert len(audit.events) == 1
    assert queue._projects == {}


def test_same_request_replay_is_idempotent_and_does_not_repeat_audit():
    service, records, backend, envelopes, audit, _ = make_service()
    first = run(service)
    second = run(service, at=NOW + timedelta(seconds=2))
    assert first.record == second.record
    assert second.status is OperationStatus.AUDIT_COMMITTED
    assert second.already_completed is True
    assert len(audit.events) == 1


def test_reusing_operation_id_with_different_reason_or_revision_is_rejected():
    service, *_ = make_service()
    run(service)
    with pytest.raises(LifecycleOperationConflictError, match="different immutable intent"):
        run(service, reason="different reason")
    with pytest.raises(LifecycleOperationConflictError):
        run(service, expected_asset_revision=2)


def test_missing_or_wrong_project_actor_fails_before_mutation():
    service, records, backend, envelopes, audit, queue = make_service()
    with pytest.raises(Exception, match="scoped to this project"):
        run(service, actor=AuthenticatedHostActor(
            actor_identity=IDENTITY, project_id="other",
            authenticated_at=NOW - timedelta(minutes=1),
            expires_at=NOW + timedelta(minutes=10),
            authentication_method="test", verification_reference="proof",
        ))
    assert records.record.status is AssetStatus.ACTIVE
    assert not envelopes.items
    assert queue._projects == {}


def test_partial_binary_failure_flags_reconciliation_and_keeps_registry_unchanged():
    service, records, backend, envelopes, audit, _ = make_service(
        fail_create_path="trash/preview/ts-th.fu.mo.ni-bg-img-2912.0001"
    )
    with pytest.raises(LifecycleOperationReconciliationRequiredError, match="registry was not changed"):
        run(service)
    assert records.record.status is AssetStatus.ACTIVE
    assert envelopes.load("lifecycle-op-0001").envelope.status is OperationStatus.RECONCILIATION_REQUIRED
    assert not audit.events


def test_actor_expiry_uses_trusted_clock_not_caller_operation_timestamp():
    service, records, backend, envelopes, audit, queue = make_service()
    expired_service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
        destination_path_resolver=lambda record, target, role: f"trash/{role}/{record.asset_id}",
        clock=lambda: NOW + timedelta(minutes=11),
    )
    with pytest.raises(Exception, match="not currently valid"):
        run(expired_service, at=NOW + timedelta(seconds=1))
    assert records.record.status is AssetStatus.ACTIVE
    assert not envelopes.items

