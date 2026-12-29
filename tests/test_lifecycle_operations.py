from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import hashlib
from types import SimpleNamespace

import pytest

from pawn_storage.audit import AuditEvent
from pawn_storage.binary_store import (
    BinaryObjectAbsenceEvidence, BinaryObjectAlreadyExistsError,
    BinaryObjectConflictError, BinaryObjectEvidence, BinaryObjectNotFoundError,
    BinaryObjectRemoteError, BinaryObjectStillPresentError,
)
from pawn_storage.creator_approval import (
    CreatorApproval, CreatorApprovalDecision, RegisteredCreatorApprovalVerifier,
)
from pawn_storage.lifecycle_operations import (
    LifecycleOperationAuthorizationError, LifecycleOperationConflictError,
    LifecycleOperationCoordinator, LifecycleOperationReconciliationRequiredError,
)
from pawn_storage.mutation_queue import ProjectMutationQueue
from pawn_storage.persistence import RegistrationConflictError
from pawn_storage.project import CreatorIdentity, ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy
from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DuplicateMetadata,
)


NOW = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)
ASSET_ID = "ts-th.fu.mo.ni-bg-img-2912.0001"


def make_registration():
    return ProjectRegistration(
        project_id="talesmith", project_code="ts", repository_owner="AsarTezpuri",
        repository_name="TS-assets", default_branch="main",
        required_paths=("assets", "previews", "registry/records", "registry/indexes",
                        "registry/state", "audit", "operations/envelopes",
                        "operations/manifests", "operations/bulk-results"),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata", allowed_purpose_codes=("bg",),
        allowed_file_type_codes=("img",), status=ProjectStatus.ACTIVE,
        created_at=NOW, updated_at=NOW,
        creator_identity=CreatorIdentity("https://identity.example", "creator-001"),
    )


def make_record(*, status=AssetStatus.ACTIVE, preview=True, repository_path="assets/2026/12/29/asset.webp",
                preview_path="previews/2026/12/29/asset.webp", operation_id="upload-op-0001",
                revision=1, updated_at=NOW, original=b"original-payload", preview_bytes=b"preview-payload"):
    values = dict(
        asset_id=ASSET_ID, project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"),
        purpose_code="bg", file_type_code="img",
        original_filename="moonlit-village.webp",
        stored_filename=f"{ASSET_ID}.webp", mime_type="image/webp", extension=".webp",
        size_bytes=len(original), sha256=hashlib.sha256(original).hexdigest(),
        uploaded_at=NOW, upload_date_local=date(2026, 12, 29),
        repository_path=repository_path, status=status, operation_id=operation_id,
        created_at=NOW, updated_at=updated_at, revision=revision,
        preview_path=preview_path if preview else None,
        preview_size_bytes=len(preview_bytes) if preview else None,
        preview_sha256=hashlib.sha256(preview_bytes).hexdigest() if preview else None,
        duplicate=DuplicateMetadata(), dependencies=(),
    )
    return AssetRecord(**values)


class MemoryAssetRecordStore:
    def __init__(self, record):
        self.record = record
        self.blob_sha = "asset-sha-1"
        self.update_calls = 0

    def load(self):
        return SimpleNamespace(record=self.record, blob_sha=self.blob_sha) if self.record else None

    def update(self, record, *, expected_sha, message):
        if expected_sha != self.blob_sha:
            raise RegistrationConflictError("stale asset record blob SHA")
        self.update_calls += 1
        self.record = record
        self.blob_sha = f"asset-sha-{self.update_calls + 1}"
        return self.blob_sha


class MemoryOperationStore:
    def __init__(self):
        self.values = {}
        self.counter = 0

    def load(self, operation_id):
        item = self.values.get(operation_id)
        return SimpleNamespace(envelope=item[0], blob_sha=item[1]) if item else None

    def create(self, envelope, *, message):
        if envelope.operation_id in self.values:
            raise RuntimeError("operation already exists")
        self.counter += 1
        sha = f"operation-sha-{self.counter}"
        self.values[envelope.operation_id] = (envelope, sha)
        return SimpleNamespace(envelope=envelope, blob_sha=sha)

    def update(self, envelope, *, expected_sha, message):
        current = self.values.get(envelope.operation_id)
        if current is None or current[1] != expected_sha:
            raise RegistrationConflictError("stale operation envelope")
        self.counter += 1
        sha = f"operation-sha-{self.counter}"
        self.values[envelope.operation_id] = (envelope, sha)
        return SimpleNamespace(envelope=envelope, blob_sha=sha)


class MemoryAuditStore:
    def __init__(self):
        self.events = {}
        self.fail_next = False
        self.append_calls = 0

    def append(self, event: AuditEvent, *, message="Append audit event"):
        self.append_calls += 1
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("simulated audit write failure")
        existing = self.events.get(event.event_id)
        if existing is not None:
            if existing != event:
                raise RuntimeError("audit event ID collision")
            return SimpleNamespace(event=existing, blob_sha=f"audit-{event.event_id}")
        self.events[event.event_id] = event
        return SimpleNamespace(event=event, blob_sha=f"audit-{event.event_id}")


class MemoryBinaryBackend:
    provider_id = "memory:AsarTezpuri/TS-assets@main"

    def __init__(self):
        self.objects = {}
        self.fail_create_paths = set()
        self.delete_calls = 0

    def _evidence(self, path, content):
        digest = hashlib.sha256(content).hexdigest()
        return BinaryObjectEvidence(path, len(content), digest, f"blob-{digest[:20]}")

    def inspect(self, path):
        if path not in self.objects:
            raise BinaryObjectNotFoundError(path)
        return self._evidence(path, self.objects[path])

    def read(self, path):
        if path not in self.objects:
            raise BinaryObjectNotFoundError(path)
        return self.objects[path]

    def create(self, path, content, *, message):
        if path in self.fail_create_paths:
            raise BinaryObjectRemoteError("simulated destination create failure")
        if path in self.objects:
            raise BinaryObjectAlreadyExistsError(path)
        self.objects[path] = content
        return self.inspect(path)

    def delete(self, path, *, expected_sha256, message):
        if path not in self.objects:
            raise BinaryObjectNotFoundError(path)
        if hashlib.sha256(self.objects[path]).hexdigest() != expected_sha256:
            raise BinaryObjectConflictError("SHA-256 changed")
        evidence = self.inspect(path)
        del self.objects[path]
        self.delete_calls += 1
        return evidence

    def verify_absent(self, path, *, role, verified_at=None):
        if path in self.objects:
            raise BinaryObjectStillPresentError(path)
        return BinaryObjectAbsenceEvidence(
            role=role, provider_id=self.provider_id, path=path,
            result="absent_verified", verification_method="memory_exact_object_lookup",
            verified_at=verified_at or NOW,
            provider_response_reference=f"memory-request-404-{role}",
        )


class AcceptingProofVerifier:
    def verify(self, approval):
        return True


def make_approval(operation_id, *, identity=None):
    return CreatorApproval(
        approval_id=f"approval-{operation_id}", project_id="talesmith",
        asset_id=ASSET_ID, operation_id=operation_id,
        transition="trash_to_permanently_deleted",
        approver_identity=identity or CreatorIdentity("https://identity.example", "creator-001"),
        decision=CreatorApprovalDecision.APPROVED, approved_at=NOW,
        scope="exact_asset_operation", integrity_reference=f"proof-{operation_id}",
    )


def make_service(record):
    record_store = MemoryAssetRecordStore(record)
    operation_store = MemoryOperationStore()
    audit_store = MemoryAuditStore()
    backend = MemoryBinaryBackend()
    original = b"original-payload"
    preview = b"preview-payload"
    backend.objects[record.repository_path] = original
    if record.preview_path is not None:
        backend.objects[record.preview_path] = preview
    service = LifecycleOperationCoordinator(
        project_registration=make_registration(),
        record_store_factory=lambda asset_id: record_store if asset_id == ASSET_ID else None,
        operation_store=operation_store, audit_store=audit_store,
        binary_backend=backend,
        dependency_graph_loader=lambda: [record_store.record] if record_store.record else [],
        mutation_queue=ProjectMutationQueue(),
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptingProofVerifier()),
    )
    return service, record_store, operation_store, audit_store, backend


def test_active_to_trash_moves_original_and_preview_and_commits_in_order():
    record = make_record()
    service, records, operations, audits, backend = make_service(record)

    receipt = service.execute(
        asset_id=ASSET_ID, target=AssetStatus.TRASH,
        operation_id="lifecycle-op-0001", actor_id="creator-001",
        reason="archive story asset", at=NOW + timedelta(seconds=1),
    )

    assert receipt.record.status is AssetStatus.TRASH
    assert receipt.record.repository_path == "trash/assets/2026/12/29/asset.webp"
    assert receipt.record.preview_path == "trash/previews/2026/12/29/asset.webp"
    assert receipt.record.operation_id == "lifecycle-op-0001"
    assert backend.objects[receipt.record.repository_path] == b"original-payload"
    assert backend.objects[receipt.record.preview_path] == b"preview-payload"
    assert "assets/2026/12/29/asset.webp" not in backend.objects
    envelope = operations.load("lifecycle-op-0001").envelope
    assert envelope.status.value == "audit_committed"
    assert {item.result for item in envelope.lifecycle_evidence.objects} == {"present_verified"}
    assert len(audits.events) == 1


def test_asset_without_preview_records_intentional_preview_absence():
    record = make_record(preview=False)
    service, records, operations, audits, backend = make_service(record)

    receipt = service.execute(
        asset_id=ASSET_ID, target=AssetStatus.TRASH,
        operation_id="lifecycle-op-0002", actor_id="creator-001",
        reason="archive without preview", at=NOW + timedelta(seconds=1),
    )

    assert receipt.record.preview_path is None
    objects = {item.role: item for item in operations.load("lifecycle-op-0002").envelope.lifecycle_evidence.objects}
    assert objects["preview"].result == "intentionally_absent"
    assert objects["original"].result == "present_verified"


def test_restore_uses_original_paths_from_prior_trash_operation_envelope():
    record = make_record()
    service, records, operations, audits, backend = make_service(record)
    trashed = service.execute(
        asset_id=ASSET_ID, target=AssetStatus.TRASH,
        operation_id="lifecycle-op-0003", actor_id="creator-001",
        reason="archive before restore", at=NOW + timedelta(seconds=1),
    ).record

    restored = service.execute(
        asset_id=ASSET_ID, target=AssetStatus.ACTIVE,
        operation_id="lifecycle-op-0004", actor_id="creator-001",
        reason="restore story asset", at=NOW + timedelta(seconds=2),
    )

    assert restored.record.status is AssetStatus.ACTIVE
    assert restored.record.repository_path == "assets/2026/12/29/asset.webp"
    assert restored.record.preview_path == "previews/2026/12/29/asset.webp"
    assert backend.objects[restored.record.repository_path] == b"original-payload"
    assert backend.objects[restored.record.preview_path] == b"preview-payload"
    assert operations.load("lifecycle-op-0004").envelope.status.value == "audit_committed"


def test_permanent_delete_requires_registered_creator_and_verifies_both_objects():
    record = make_record(
        status=AssetStatus.TRASH,
        repository_path="trash/assets/2026/12/29/asset.webp",
        preview_path="trash/previews/2026/12/29/asset.webp",
        operation_id="lifecycle-op-0000", revision=2,
    )
    service, records, operations, audits, backend = make_service(record)
    approval = make_approval("lifecycle-op-0005")

    receipt = service.execute(
        asset_id=ASSET_ID, target=AssetStatus.PERMANENTLY_DELETED,
        operation_id="lifecycle-op-0005", actor_id="creator-001",
        reason="creator-approved permanent cleanup", at=NOW + timedelta(seconds=3),
        creator_approval=approval,
    )

    assert receipt.record.status is AssetStatus.PERMANENTLY_DELETED
    assert receipt.record.operation_id == "lifecycle-op-0005"
    assert "trash/assets/2026/12/29/asset.webp" not in backend.objects
    assert "trash/previews/2026/12/29/asset.webp" not in backend.objects
    objects = {item.role: item for item in operations.load("lifecycle-op-0005").envelope.lifecycle_evidence.objects}
    assert objects["original"].result == "absent_verified"
    assert objects["preview"].result == "absent_verified"


def test_partial_preview_move_requires_reconciliation_and_does_not_commit_record():
    record = make_record()
    service, records, operations, audits, backend = make_service(record)
    backend.fail_create_paths.add("trash/previews/2026/12/29/asset.webp")

    with pytest.raises(LifecycleOperationReconciliationRequiredError, match="partial or uncertain"):
        service.execute(
            asset_id=ASSET_ID, target=AssetStatus.TRASH,
            operation_id="lifecycle-op-0006", actor_id="creator-001",
            reason="archive with partial preview failure", at=NOW + timedelta(seconds=1),
        )

    assert records.record.status is AssetStatus.ACTIVE
    envelope = operations.load("lifecycle-op-0006").envelope
    assert envelope.status.value == "reconciliation_required"
    objects = {item.role: item for item in envelope.lifecycle_evidence.objects}
    assert objects["original"].result == "present_verified"
    assert objects["preview"].result == "unknown"


def test_audit_failure_keeps_registry_commit_and_retry_does_not_repeat_remote_move():
    record = make_record()
    service, records, operations, audits, backend = make_service(record)
    audits.fail_next = True

    with pytest.raises(RuntimeError, match="audit write failure"):
        service.execute(
            asset_id=ASSET_ID, target=AssetStatus.TRASH,
            operation_id="lifecycle-op-0007", actor_id="creator-001",
            reason="archive with audit retry", at=NOW + timedelta(seconds=1),
        )
    assert records.record.status is AssetStatus.TRASH
    assert operations.load("lifecycle-op-0007").envelope.status.value == "registry_committed"
    delete_calls = backend.delete_calls

    receipt = service.execute(
        asset_id=ASSET_ID, target=AssetStatus.TRASH,
        operation_id="lifecycle-op-0007", actor_id="creator-001",
        reason="archive with audit retry", at=NOW + timedelta(seconds=2),
    )

    assert receipt.record.status is AssetStatus.TRASH
    assert operations.load("lifecycle-op-0007").envelope.status.value == "audit_committed"
    assert backend.delete_calls == delete_calls
    assert len(audits.events) == 1


def test_replay_after_audit_commit_is_idempotent_and_reason_is_fingerprint_bound():
    record = make_record()
    service, records, operations, audits, backend = make_service(record)
    service.execute(
        asset_id=ASSET_ID, target=AssetStatus.TRASH,
        operation_id="lifecycle-op-0008", actor_id="creator-001",
        reason="archive once", at=NOW + timedelta(seconds=1),
    )
    delete_calls = backend.delete_calls

    replay = service.execute(
        asset_id=ASSET_ID, target=AssetStatus.TRASH,
        operation_id="lifecycle-op-0008", actor_id="creator-001",
        reason="archive once", at=NOW + timedelta(seconds=2),
    )
    assert replay.already_completed is True
    assert backend.delete_calls == delete_calls

    with pytest.raises(LifecycleOperationConflictError, match="committed operation context"):
        service.execute(
            asset_id=ASSET_ID, target=AssetStatus.TRASH,
            operation_id="lifecycle-op-0008", actor_id="creator-001",
            reason="changed reason", at=NOW + timedelta(seconds=3),
        )


def test_wrong_creator_approval_is_persisted_as_failed_check_without_remote_action():
    record = make_record(
        status=AssetStatus.TRASH,
        repository_path="trash/assets/2026/12/29/asset.webp",
        preview_path="trash/previews/2026/12/29/asset.webp",
        operation_id="lifecycle-op-0000", revision=2,
    )
    service, records, operations, audits, backend = make_service(record)
    approval = make_approval(
        "lifecycle-op-0009",
        identity=CreatorIdentity("https://identity.example", "not-the-creator"),
    )

    with pytest.raises(LifecycleOperationAuthorizationError, match="registered creator"):
        service.execute(
            asset_id=ASSET_ID, target=AssetStatus.PERMANENTLY_DELETED,
            operation_id="lifecycle-op-0009", actor_id="host",
            reason="reject non-creator", at=NOW + timedelta(seconds=1),
            creator_approval=approval,
        )

    envelope = operations.load("lifecycle-op-0009").envelope
    assert envelope.status.value == "prepared"
    assert any(ref.startswith("approval-rejected:") for ref in envelope.evidence_references)
    assert records.record.status is AssetStatus.TRASH
    assert backend.delete_calls == 0
