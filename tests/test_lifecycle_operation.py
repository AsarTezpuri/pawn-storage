from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
from threading import Barrier, Thread

import pytest

from pawn_storage.audit import AuditEvent, StoredAuditEvent
from pawn_storage.binary_store import (
    BinaryObjectAbsenceEvidence, BinaryObjectEvidence, BinaryObjectNotFoundError,
    BinaryObjectRemoteError, BinaryObjectStillPresentError,
)
from pawn_storage.host_auth import AuthenticatedHostActor
from pawn_storage.dependency_graph import BlockingDependencyError
from pawn_storage.lifecycle import InvalidAssetTransitionError
from pawn_storage.creator_approval import (
    CreatorApproval, CreatorApprovalDecision, RegisteredCreatorApprovalVerifier,
)
from pawn_storage.lifecycle_objects import LifecycleObjectExecutor
from pawn_storage.lifecycle_operation import (
    LifecycleOperationConflictError, LifecycleOperationCoordinator,
    LifecycleOperationReconciliationRequiredError,
)
from pawn_storage.mutation_queue import ProjectMutationQueue
from pawn_storage.operation_envelope import (
    OperationEnvelope, OperationStatus, StoredOperationEnvelope,
)
from pawn_storage.persistence import RegistrationConflictError, RegistrationRemoteError
from pawn_storage.project import CreatorIdentity, ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy
from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DependencyReference, DuplicateMetadata,
)


NOW = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
IDENTITY = CreatorIdentity("https://identity.example", "actor-42")


class AcceptApprovalProof:
    def verify(self, approval):
        return True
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
        self.owner, self.repository, self.branch = "TasavvurSmith", "ResourceMason-TS", "main"
        self.path = "registry/records/asset.json"
        self.fail_update_once = False
        self.fail_remote_before_update_once = False
        self.fail_remote_after_update_once = False
        self.fail_load_once = False
        self.update_calls = 0

    def load(self):
        if self.fail_load_once:
            self.fail_load_once = False
            raise RegistrationRemoteError("simulated registry read-back outage")
        if self.record is None:
            return None
        return type("Stored", (), {"record": self.record, "blob_sha": self.sha})()

    def update(self, record, *, expected_sha, message):
        self.update_calls += 1
        if self.fail_update_once:
            self.fail_update_once = False
            raise RegistrationConflictError("simulated registry CAS conflict")
        if expected_sha != self.sha:
            raise RegistrationConflictError("stale registry SHA")
        if self.fail_remote_before_update_once:
            self.fail_remote_before_update_once = False
            self.fail_load_once = True
            raise RegistrationRemoteError("simulated lost/ambiguous registry write response")
        self.record = record
        self.sha = "record-sha-2"
        if self.fail_remote_after_update_once:
            self.fail_remote_after_update_once = False
            raise RegistrationRemoteError("simulated registry commit with lost acknowledgement")
        return self.sha


class MemoryEnvelopeStore:
    def __init__(self):
        self.owner, self.repository, self.branch = "TasavvurSmith", "ResourceMason-TS", "main"
        self.root = "operations/envelopes"
        self.items = {}
        self.fail_load_once = False
        self.fail_remote_after_status_once = None
        self.fail_remote_after_create_once = False
        self.fail_create_readback_once = False
        self.fail_conflict_create_once = False

    def load(self, operation_id):
        if self.fail_load_once:
            self.fail_load_once = False
            raise RegistrationRemoteError("simulated envelope read-back outage")
        return self.items.get(operation_id)

    def create(self, envelope, *, message):
        if self.fail_conflict_create_once:
            self.fail_conflict_create_once = False
            self.items[envelope.operation_id] = StoredOperationEnvelope(envelope, "env-sha-1")
            self.fail_load_once = True
            raise RegistrationConflictError("simulated concurrent prepared-envelope creation")
        if envelope.operation_id in self.items:
            raise RegistrationConflictError("operation exists")
        stored = StoredOperationEnvelope(envelope, "env-sha-1")
        self.items[envelope.operation_id] = stored
        if self.fail_remote_after_create_once:
            self.fail_remote_after_create_once = False
            if self.fail_create_readback_once:
                self.fail_create_readback_once = False
                self.fail_load_once = True
            raise RegistrationRemoteError("simulated lost prepared-envelope create acknowledgement")
        return stored

    def update(self, envelope, *, expected_sha, message):
        old = self.items[envelope.operation_id]
        if old.blob_sha != expected_sha:
            raise RegistrationConflictError("stale envelope SHA")
        stored = StoredOperationEnvelope(envelope, f"env-sha-{envelope.revision}")
        self.items[envelope.operation_id] = stored
        if envelope.status.value == self.fail_remote_after_status_once:
            self.fail_remote_after_status_once = None
            self.fail_load_once = True
            raise RegistrationRemoteError("simulated lost envelope checkpoint acknowledgement")
        return stored


class MemoryBinaryBackend:
    provider_id = "fake:assets@main"

    def __init__(
        self, values, fail_create_path=None, timeout_after_create_path=None,
        fail_delete_path=None, timeout_after_delete_path=None,
    ):
        self.owner, self.repository, self.branch = "TasavvurSmith", "ResourceMason-TS", "main"
        self.values = dict(values)
        self.fail_create_path = fail_create_path
        self.timeout_after_create_path = timeout_after_create_path
        self.fail_delete_path = fail_delete_path
        self.timeout_after_delete_path = timeout_after_delete_path
        self.create_calls = []
        self.delete_calls = []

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
        self.create_calls.append(path)
        if path == self.fail_create_path:
            raise RuntimeError("simulated create uncertainty")
        self.values[path] = content
        if path == self.timeout_after_create_path:
            raise TimeoutError("simulated provider timeout after accepting create")
        return self.inspect(path)

    def delete(self, path, *, expected_sha256, message):
        self.delete_calls.append(path)
        current = self.inspect(path)
        if current.sha256 != expected_sha256:
            raise RuntimeError("hash mismatch")
        if path == self.fail_delete_path:
            raise BinaryObjectRemoteError("simulated source deletion failure")
        del self.values[path]
        if path == self.timeout_after_delete_path:
            raise BinaryObjectRemoteError("simulated provider timeout after accepting delete")
        return current

    def verify_absent(self, path, *, role, verified_at=None):
        if path in self.values:
            raise BinaryObjectStillPresentError("object still present")
        return BinaryObjectAbsenceEvidence(
            role=role, provider_id=self.provider_id, path=path,
            result="absent_verified", verification_method="fake-exact-absence",
            verified_at=verified_at or NOW, provider_response_reference=f"fake-404-{role}",
        )


class MemoryAuditStore:
    def __init__(self):
        self.owner, self.repository, self.branch = "TasavvurSmith", "ResourceMason-TS", "main"
        self.root = "audit"
        self.events = {}
        self.fail_after_append_once = False
        self.fail_readback_once = False
        self.append_calls = []

    def append(self, event, *, message="Append audit event"):
        self.append_calls.append(event.event_id)
        old = self.events.get(event.event_id)
        if old is not None and old.event.to_json() != event.to_json():
            raise RuntimeError("audit ID conflict")
        stored = old or StoredAuditEvent(event, "audit-sha-1")
        self.events[event.event_id] = stored
        if self.fail_after_append_once:
            self.fail_after_append_once = False
            if self.fail_readback_once:
                self.fail_readback_once = False
                raise RuntimeError("simulated audit read-back outage")
            raise RuntimeError("simulated lost audit acknowledgement")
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



def make_registration():
    return ProjectRegistration(
        project_id="talesmith", project_code="ts", repository_owner="TasavvurSmith",
        repository_name="ResourceMason-TS", default_branch="main",
        required_paths=("assets", "previews", "trash", "registry/records", "registry/indexes",
                        "registry/state", "audit", "operations/envelopes",
                        "operations/manifests", "operations/bulk-results"),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata", allowed_purpose_codes=("bg",),
        allowed_file_type_codes=("img",), status=ProjectStatus.ACTIVE,
        created_at=NOW, updated_at=NOW, creator_identity=IDENTITY,
    )


@pytest.mark.parametrize(
    "binding_target",
    ["record_store", "envelope_store", "binary backend", "audit_store"],
)
def test_lifecycle_coordinator_rejects_store_bound_to_another_project_repository(binding_target):
    _, records, backend, envelopes, audit, queue = make_service()
    selected = {
        "record_store": records,
        "envelope_store": envelopes,
        "binary backend": backend,
        "audit_store": audit,
    }[binding_target]
    selected.repository = "another-project-assets"

    with pytest.raises(ValueError, match=f"{binding_target} repository"):
        LifecycleOperationCoordinator(
            project_id="talesmith", record_store=records, envelope_store=envelopes,
            object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
            mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
            destination_path_resolver=lambda record, target, role: f"unused/{role}/{record.asset_id}",
            project_registration=make_registration(),
            approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
            clock=lambda: NOW,
        )


@pytest.mark.parametrize(
    "binding_target,attribute",
    [
        ("record_store", "path"),
        ("envelope_store", "root"),
        ("audit_store", "root"),
    ],
)
def test_lifecycle_store_paths_must_be_inside_registered_roots(binding_target, attribute):
    _, records, backend, envelopes, audit, queue = make_service()
    selected = {
        "record_store": records,
        "envelope_store": envelopes,
        "audit_store": audit,
    }[binding_target]
    setattr(selected, attribute, "unregistered/state.json")

    with pytest.raises(ValueError, match="outside the project's registered required paths"):
        LifecycleOperationCoordinator(
            project_id="talesmith", record_store=records, envelope_store=envelopes,
            object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
            mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
            destination_path_resolver=lambda record, target, role: f"trash/{role}/{record.asset_id}",
            project_registration=make_registration(),
            approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
            clock=lambda: NOW,
        )





def test_active_to_trash_is_rejected_before_operation_envelope_or_binary_mutation():
    service, records, backend, envelopes, audit, _ = make_service()
    with pytest.raises(InvalidAssetTransitionError, match="not permitted"):
        run(service)
    assert records.record.status is AssetStatus.ACTIVE
    assert backend.values == {"assets/scene.webp": b"data", "previews/scene.webp": b"prv"}
    assert envelopes.items == {}
    assert audit.events == {}


def test_active_to_permanently_deleted_runs_without_a_trash_intermediate():
    _, records, backend, envelopes, audit, queue = make_service()
    registration = make_registration()
    operation_id = "lifecycle-op-0002"
    approval = CreatorApproval(
        approval_id="approval-active-delete", project_id="talesmith",
        asset_id=records.record.asset_id, operation_id=operation_id,
        transition="active_to_permanently_deleted", approver_identity=IDENTITY,
        decision=CreatorApprovalDecision.APPROVED, approved_at=NOW,
        scope="exact_asset_operation", integrity_reference="signed-active-delete-proof",
    )
    service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
        destination_path_resolver=lambda record, target, role: f"unused/{role}/{record.asset_id}",
        project_registration=registration,
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
        clock=lambda: NOW + timedelta(seconds=2),
    )
    result = service.execute(
        asset_id=records.record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
        operation_id=operation_id, expected_asset_revision=1,
        reason="creator-approved direct permanent removal", actor=ACTOR,
        creator_approval=approval, at=NOW + timedelta(seconds=2),
    )
    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert result.record.status is AssetStatus.PERMANENTLY_DELETED
    assert backend.values == {}
    stored = envelopes.load(operation_id)
    assert stored.envelope.lifecycle_evidence.transition == "active_to_permanently_deleted"
    assert len(audit.events) == 1
