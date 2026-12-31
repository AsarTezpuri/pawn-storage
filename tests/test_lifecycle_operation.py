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
        self.owner, self.repository, self.branch = "AsarTezpuri", "TS-assets", "main"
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
        self.owner, self.repository, self.branch = "AsarTezpuri", "TS-assets", "main"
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
        self.owner, self.repository, self.branch = "AsarTezpuri", "TS-assets", "main"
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
        self.owner, self.repository, self.branch = "AsarTezpuri", "TS-assets", "main"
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


@pytest.mark.parametrize(
    ("checkpoint", "record_status_after_failure", "audit_events_after_failure", "binary_calls_after_failure"),
    [
        (OperationStatus.REMOTE_STARTED, AssetStatus.ACTIVE, 0, 0),
        (OperationStatus.REMOTE_VERIFIED, AssetStatus.ACTIVE, 0, 2),
        (OperationStatus.REGISTRY_COMMITTED, AssetStatus.TRASH, 0, 2),
        (OperationStatus.AUDIT_COMMITTED, AssetStatus.TRASH, 1, 2),
    ],
    ids=("remote-started", "remote-verified", "registry-committed", "audit-committed"),
)
def test_uncertain_checkpoint_recovers_without_repeating_binary_operations(
    checkpoint, record_status_after_failure, audit_events_after_failure, binary_calls_after_failure,
):
    service, records, backend, envelopes, audit, _ = make_service()
    envelopes.fail_remote_after_status_once = checkpoint.value

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="checkpoint write outcome and read-back are uncertain",
    ):
        run(service)

    stored = envelopes.load("lifecycle-op-0001")
    assert stored.envelope.status is checkpoint
    assert records.record.status is record_status_after_failure
    assert len(backend.create_calls) == binary_calls_after_failure
    assert len(backend.delete_calls) == binary_calls_after_failure
    assert len(audit.events) == audit_events_after_failure

    recovered = run(service, at=NOW + timedelta(seconds=2))

    assert recovered.status is OperationStatus.AUDIT_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1
    assert len(audit.append_calls) == 1


def test_prepared_envelope_create_acknowledgement_loss_recovers_from_exact_readback():
    service, records, backend, envelopes, audit, _ = make_service()
    envelopes.fail_remote_after_create_once = True

    result = run(service)

    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert envelopes.load("lifecycle-op-0001").envelope.status is OperationStatus.AUDIT_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1


def test_prepared_envelope_create_readback_outage_blocks_side_effects_until_retry():
    service, records, backend, envelopes, audit, _ = make_service()
    envelopes.fail_remote_after_create_once = True
    envelopes.fail_create_readback_once = True

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="prepared envelope create outcome and read-back are uncertain",
    ):
        run(service)

    assert envelopes.load("lifecycle-op-0001").envelope.status is OperationStatus.PREPARED
    assert records.record.status is AssetStatus.ACTIVE
    assert backend.create_calls == []
    assert backend.delete_calls == []
    assert audit.events == {}

    recovered = run(service, at=NOW + timedelta(seconds=2))

    assert recovered.status is OperationStatus.AUDIT_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1


def test_prepared_envelope_conflict_with_readback_outage_is_reconciliation_required():
    service, records, backend, envelopes, audit, _ = make_service()
    envelopes.fail_conflict_create_once = True

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="prepared envelope conflict and read-back are uncertain",
    ):
        run(service)

    stored = envelopes.load("lifecycle-op-0001")
    assert stored.envelope.status is OperationStatus.PREPARED
    assert records.record.status is AssetStatus.ACTIVE
    assert backend.create_calls == []
    assert backend.delete_calls == []
    assert audit.events == {}

    recovered = run(service, at=NOW + timedelta(seconds=2))

    assert recovered.status is OperationStatus.AUDIT_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1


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



def make_registration():
    return ProjectRegistration(
        project_id="talesmith", project_code="ts", repository_owner="AsarTezpuri",
        repository_name="TS-assets", default_branch="main",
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


def test_lifecycle_source_asset_path_outside_registered_roots_fails_before_side_effects():
    service, records, backend, envelopes, audit, queue = make_service()
    records.record = make_record(repository_path="unregistered/scene.webp")
    service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
        destination_path_resolver=lambda record, target, role: f"trash/{role}/{record.asset_id}",
        project_registration=make_registration(),
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
        clock=lambda: NOW,
    )

    with pytest.raises(ValueError, match="asset original path is outside"):
        run(service)

    assert backend.create_calls == []
    assert backend.delete_calls == []
    assert envelopes.items == {}


def test_lifecycle_destination_path_outside_registered_roots_fails_before_side_effects():
    service, records, backend, envelopes, audit, queue = make_service()
    service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
        destination_path_resolver=lambda record, target, role: f"unregistered/{role}/{record.asset_id}",
        project_registration=make_registration(),
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
        clock=lambda: NOW,
    )

    with pytest.raises(ValueError, match="destination path is outside"):
        run(service)

    assert backend.create_calls == []
    assert backend.delete_calls == []
    assert envelopes.items == {}


class AcceptApprovalProof:
    def verify(self, approval):
        return True


def test_legacy_trash_asset_restore_is_rejected_before_provider_or_registry_mutation():
    service, records, backend, envelopes, audit, _ = make_service()
    trashed = run(service)
    assert trashed.record.status is AssetStatus.TRASH
    original_values = dict(backend.values)
    original_create_calls = list(backend.create_calls)
    original_delete_calls = list(backend.delete_calls)
    original_revision = records.record.revision

    with pytest.raises(InvalidAssetTransitionError, match="not permitted"):
        run(
            service, target=AssetStatus.ACTIVE, operation_id="lifecycle-op-0002",
            expected_asset_revision=2, reason="restore asset",
            at=NOW + timedelta(seconds=2),
        )

    assert backend.values == original_values
    assert backend.create_calls == original_create_calls
    assert backend.delete_calls == original_delete_calls
    assert records.record.revision == original_revision
    assert records.record.status is AssetStatus.TRASH
    assert envelopes.items.keys() == {"lifecycle-op-0001"}
    assert len(audit.events) == 1


def test_trash_to_permanently_deleted_requires_creator_approval_and_absence():
    service, records, backend, envelopes, audit, queue = make_service()
    trashed = run(service)
    assert trashed.record.status is AssetStatus.TRASH
    permanent_operation_id = "lifecycle-op-0002"
    approval = CreatorApproval(
        approval_id="approval-0001", project_id="talesmith",
        asset_id=trashed.record.asset_id, operation_id=permanent_operation_id,
        transition="trash_to_permanently_deleted", approver_identity=IDENTITY,
        decision=CreatorApprovalDecision.APPROVED, approved_at=NOW + timedelta(seconds=2),
        scope="exact_asset_operation", integrity_reference="signed-approval-proof-1",
    )
    permanent_service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
        destination_path_resolver=lambda record, target, role: f"unused/{role}/{record.asset_id}",
        project_registration=make_registration(),
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
        clock=lambda: NOW + timedelta(seconds=3),
    )
    result = permanent_service.execute(
        asset_id=trashed.record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
        operation_id=permanent_operation_id, expected_asset_revision=2,
        reason="creator-approved permanent removal", actor=ACTOR,
        creator_approval=approval, at=NOW + timedelta(seconds=3),
    )
    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert result.record.status is AssetStatus.PERMANENTLY_DELETED
    assert "trash/original/ts-th.fu.mo.ni-bg-img-2912.0001" not in backend.values
    assert "trash/preview/ts-th.fu.mo.ni-bg-img-2912.0001" not in backend.values
    assert len(audit.events) == 2


def test_registry_cas_conflict_is_flagged_and_never_repeats_binary_operations():
    service, records, backend, envelopes, audit, _ = make_service()
    records.fail_update_once = True

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="compare-and-swap conflict",
    ):
        run(service)

    stored = envelopes.load("lifecycle-op-0001")
    assert stored.envelope.status is OperationStatus.RECONCILIATION_REQUIRED
    assert records.record.status is AssetStatus.ACTIVE
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert not audit.events

    with pytest.raises(LifecycleOperationReconciliationRequiredError, match="flagged for reconciliation"):
        run(service, at=NOW + timedelta(seconds=2))

    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert records.record.status is AssetStatus.ACTIVE


def test_audit_append_uncertainty_retries_only_stable_idempotent_audit_event():
    service, records, backend, envelopes, audit, _ = make_service()
    audit.fail_after_append_once = True

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="audit append is uncertain",
    ):
        run(service)

    stored = envelopes.load("lifecycle-op-0001")
    assert stored.envelope.status is OperationStatus.REGISTRY_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    assert len(audit.events) == 1
    assert len(audit.append_calls) == 1
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2

    result = run(service, at=NOW + timedelta(seconds=2))

    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert len(audit.events) == 1
    assert len(audit.append_calls) == 2
    assert audit.append_calls[0] == audit.append_calls[1]
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2


def test_permanent_delete_dependency_block_is_checked_before_binary_deletion():
    service, records, backend, envelopes, audit, queue = make_service()
    trashed = run(service)
    dependent = make_record(
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0002",
        dependencies=(DependencyReference("blocking", trashed.record.asset_id),),
    )
    operation_id = "lifecycle-op-0002"
    approval = CreatorApproval(
        approval_id="approval-block-0001", project_id="talesmith",
        asset_id=trashed.record.asset_id, operation_id=operation_id,
        transition="trash_to_permanently_deleted", approver_identity=IDENTITY,
        decision=CreatorApprovalDecision.APPROVED, approved_at=NOW + timedelta(seconds=2),
        scope="exact_asset_operation", integrity_reference="signed-approval-proof-block-1",
    )
    permanent_service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue,
        dependency_graph_loader=lambda: [records.record, dependent],
        destination_path_resolver=lambda record, target, role: f"unused/{role}/{record.asset_id}",
        project_registration=make_registration(),
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
        clock=lambda: NOW + timedelta(seconds=3),
    )

    with pytest.raises(BlockingDependencyError, match="blocked by active/trash dependents"):
        permanent_service.execute(
            asset_id=trashed.record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
            operation_id=operation_id, expected_asset_revision=2,
            reason="creator-approved permanent removal", actor=ACTOR,
            creator_approval=approval, at=NOW + timedelta(seconds=3),
        )

    stored = envelopes.load(operation_id)
    assert stored.envelope.status is OperationStatus.PREPARED
    assert records.record.status is AssetStatus.TRASH
    assert "trash/original/ts-th.fu.mo.ni-bg-img-2912.0001" in backend.values
    assert "trash/preview/ts-th.fu.mo.ni-bg-img-2912.0001" in backend.values
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1


def test_rejected_creator_approval_fails_before_preparing_or_deleting():
    service, records, backend, envelopes, audit, queue = make_service()
    trashed = run(service)
    operation_id = "lifecycle-op-0002"
    approval = CreatorApproval(
        approval_id="approval-rejected-0001", project_id="talesmith",
        asset_id=trashed.record.asset_id, operation_id=operation_id,
        transition="trash_to_permanently_deleted", approver_identity=IDENTITY,
        decision=CreatorApprovalDecision.REJECTED, approved_at=NOW + timedelta(seconds=2),
        scope="exact_asset_operation", integrity_reference="signed-approval-proof-rejected-1",
        reason="creator declined",
    )
    permanent_service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
        destination_path_resolver=lambda record, target, role: f"unused/{role}/{record.asset_id}",
        project_registration=make_registration(),
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
        clock=lambda: NOW + timedelta(seconds=3),
    )

    with pytest.raises(InvalidAssetTransitionError, match="rejected permanent deletion"):
        permanent_service.execute(
            asset_id=trashed.record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
            operation_id=operation_id, expected_asset_revision=2,
            reason="creator-approved permanent removal", actor=ACTOR,
            creator_approval=approval, at=NOW + timedelta(seconds=3),
        )

    assert envelopes.load(operation_id) is None
    assert records.record.status is AssetStatus.TRASH
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1


def test_original_object_timeout_after_provider_acceptance_blocks_automatic_replay():
    service, records, backend, envelopes, audit, _ = make_service()
    backend.timeout_after_create_path = (
        "trash/original/ts-th.fu.mo.ni-bg-img-2912.0001"
    )

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="binary operation did not reach verified completion",
    ):
        run(service)

    stored = envelopes.load("lifecycle-op-0001")
    assert stored.envelope.status is OperationStatus.RECONCILIATION_REQUIRED
    assert records.record.status is AssetStatus.ACTIVE
    # The provider accepted the destination write but the acknowledgement was lost.
    assert backend.values["trash/original/ts-th.fu.mo.ni-bg-img-2912.0001"] == b"data"
    assert backend.values["assets/scene.webp"] == b"data"
    assert backend.values["previews/scene.webp"] == b"prv"
    assert len(backend.create_calls) == 1
    assert not backend.delete_calls
    assert not audit.events

    with pytest.raises(LifecycleOperationReconciliationRequiredError, match="flagged for reconciliation"):
        run(service, at=NOW + timedelta(seconds=2))

    assert len(backend.create_calls) == 1
    assert not backend.delete_calls
    assert records.record.status is AssetStatus.ACTIVE


def test_concurrent_same_operation_replay_serializes_without_duplicate_side_effects():
    service, records, backend, envelopes, audit, _ = make_service()
    start = Barrier(3)
    results = []
    errors = []

    def invoke():
        try:
            start.wait(timeout=5)
            results.append(run(service))
        except Exception as exc:
            errors.append(exc)

    workers = [Thread(target=invoke) for _ in range(2)]
    for worker in workers:
        worker.start()
    start.wait(timeout=5)
    for worker in workers:
        worker.join(timeout=10)

    assert all(not worker.is_alive() for worker in workers)
    assert not errors
    assert len(results) == 2
    assert results[0].record == results[1].record
    assert all(result.status is OperationStatus.AUDIT_COMMITTED for result in results)
    assert records.record.status is AssetStatus.TRASH
    assert len(envelopes.items) == 1
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1


def test_registry_remote_acknowledgement_loss_is_resolved_by_exact_readback():
    service, records, backend, envelopes, audit, _ = make_service()
    records.fail_remote_after_update_once = True

    result = run(service)

    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    assert envelopes.load("lifecycle-op-0001").envelope.status is OperationStatus.AUDIT_COMMITTED
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1


def test_registry_remote_write_and_readback_uncertainty_requires_reconciliation():
    service, records, backend, envelopes, audit, _ = make_service()
    records.fail_remote_before_update_once = True

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="registry write outcome and read-back are uncertain",
    ):
        run(service)

    stored = envelopes.load("lifecycle-op-0001")
    assert stored.envelope.status is OperationStatus.RECONCILIATION_REQUIRED
    assert records.record.status is AssetStatus.ACTIVE
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert not audit.events

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="flagged for reconciliation",
    ):
        run(service, at=NOW + timedelta(seconds=2))

    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert records.record.status is AssetStatus.ACTIVE


def test_concurrent_distinct_operations_for_same_asset_allow_only_one_revision_winner():
    service, records, backend, envelopes, audit, _ = make_service()
    start = Barrier(3)
    results = []
    errors = []

    def invoke(operation_id):
        try:
            start.wait(timeout=5)
            results.append(run(service, operation_id=operation_id))
        except Exception as exc:
            errors.append(exc)

    workers = [
        Thread(target=invoke, args=("lifecycle-op-concurrent-a",)),
        Thread(target=invoke, args=("lifecycle-op-concurrent-b",)),
    ]
    for worker in workers:
        worker.start()
    start.wait(timeout=5)
    for worker in workers:
        worker.join(timeout=10)

    assert all(not worker.is_alive() for worker in workers)
    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], LifecycleOperationConflictError)
    assert "revision does not match" in str(errors[0])
    assert records.record.status is AssetStatus.TRASH
    assert records.record.operation_id in {
        "lifecycle-op-concurrent-a", "lifecycle-op-concurrent-b"
    }
    assert len(envelopes.items) == 1
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2
    assert len(audit.events) == 1


def test_permanent_delete_replay_with_changed_approval_payload_is_rejected():
    service, records, backend, envelopes, audit, queue = make_service()
    trashed = run(service)
    operation_id = "lifecycle-op-permanent-replay"
    approval = CreatorApproval(
        approval_id="approval-original-0001", project_id="talesmith",
        asset_id=trashed.record.asset_id, operation_id=operation_id,
        transition="trash_to_permanently_deleted", approver_identity=IDENTITY,
        decision=CreatorApprovalDecision.APPROVED, approved_at=NOW + timedelta(seconds=2),
        scope="exact_asset_operation", integrity_reference="signed-proof-original",
    )
    permanent_service = LifecycleOperationCoordinator(
        project_id="talesmith", record_store=records, envelope_store=envelopes,
        object_executor=LifecycleObjectExecutor(backend), audit_store=audit,
        mutation_queue=queue, dependency_graph_loader=lambda: [records.record],
        destination_path_resolver=lambda record, target, role: f"unused/{role}/{record.asset_id}",
        project_registration=make_registration(),
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptApprovalProof()),
        clock=lambda: NOW + timedelta(seconds=3),
    )
    args = dict(
        asset_id=trashed.record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
        operation_id=operation_id, expected_asset_revision=2,
        reason="creator-approved permanent removal", actor=ACTOR,
        at=NOW + timedelta(seconds=3),
    )
    result = permanent_service.execute(**args, creator_approval=approval)
    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert len(backend.delete_calls) == 4
    changed_approval = CreatorApproval(
        approval_id="approval-altered-0001", project_id="talesmith",
        asset_id=trashed.record.asset_id, operation_id=operation_id,
        transition="trash_to_permanently_deleted", approver_identity=IDENTITY,
        decision=CreatorApprovalDecision.APPROVED, approved_at=NOW + timedelta(seconds=2),
        scope="exact_asset_operation", integrity_reference="signed-proof-altered",
    )

    with pytest.raises(
        LifecycleOperationConflictError,
        match="different approval or request payload",
    ):
        permanent_service.execute(**args, creator_approval=changed_approval)

    assert records.record.status is AssetStatus.PERMANENTLY_DELETED
    assert len(backend.delete_calls) == 4
    assert len(audit.events) == 2


def test_original_source_delete_timeout_after_acceptance_recovers_from_exact_absence():
    service, records, backend, envelopes, audit, _ = make_service()
    backend.timeout_after_delete_path = "assets/scene.webp"

    result = run(service)

    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    # The provider accepted deletion; the executor confirms exact source absence
    # instead of treating the lost acknowledgement as proof of failure.
    assert backend.values["trash/original/ts-th.fu.mo.ni-bg-img-2912.0001"] == b"data"
    assert "assets/scene.webp" not in backend.values
    assert "previews/scene.webp" not in backend.values
    assert backend.values["trash/preview/ts-th.fu.mo.ni-bg-img-2912.0001"] == b"prv"
    assert len(backend.create_calls) == 2
    assert backend.delete_calls == ["assets/scene.webp", "previews/scene.webp"]
    assert envelopes.load("lifecycle-op-0001").envelope.status is OperationStatus.AUDIT_COMMITTED
    assert len(audit.events) == 1


def test_preview_source_delete_timeout_after_acceptance_recovers_from_exact_absence():
    service, records, backend, envelopes, audit, _ = make_service()
    backend.timeout_after_delete_path = "previews/scene.webp"

    result = run(service)

    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    assert backend.values["trash/original/ts-th.fu.mo.ni-bg-img-2912.0001"] == b"data"
    assert backend.values["trash/preview/ts-th.fu.mo.ni-bg-img-2912.0001"] == b"prv"
    assert "assets/scene.webp" not in backend.values
    assert "previews/scene.webp" not in backend.values
    assert len(backend.create_calls) == 2
    assert backend.delete_calls == ["assets/scene.webp", "previews/scene.webp"]
    assert envelopes.load("lifecycle-op-0001").envelope.status is OperationStatus.AUDIT_COMMITTED
    assert len(audit.events) == 1


def test_preview_source_delete_failure_preserves_partial_original_preview_evidence():
    service, records, backend, envelopes, audit, _ = make_service()
    backend.fail_delete_path = "previews/scene.webp"

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="binary operation did not reach verified completion",
    ):
        run(service)

    stored = envelopes.load("lifecycle-op-0001")
    evidence = stored.envelope.lifecycle_evidence
    assert stored.envelope.status is OperationStatus.RECONCILIATION_REQUIRED
    assert evidence.objects[0].role == "original"
    assert evidence.objects[0].result == "present_verified"
    assert evidence.objects[1].role == "preview"
    assert evidence.objects[1].result == "unknown"
    assert records.record.status is AssetStatus.ACTIVE
    assert "assets/scene.webp" not in backend.values
    assert backend.values["trash/original/ts-th.fu.mo.ni-bg-img-2912.0001"] == b"data"
    assert backend.values["previews/scene.webp"] == b"prv"
    assert backend.values["trash/preview/ts-th.fu.mo.ni-bg-img-2912.0001"] == b"prv"
    assert backend.delete_calls == ["assets/scene.webp", "previews/scene.webp"]
    assert not audit.events

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="flagged for reconciliation",
    ):
        run(service, at=NOW + timedelta(seconds=2))

    assert backend.delete_calls == ["assets/scene.webp", "previews/scene.webp"]
    assert records.record.status is AssetStatus.ACTIVE



def test_audit_append_retries_after_readback_outage_with_same_immutable_event_id():
    service, records, backend, envelopes, audit, _ = make_service()
    audit.fail_after_append_once = True
    audit.fail_readback_once = True

    with pytest.raises(
        LifecycleOperationReconciliationRequiredError,
        match="audit append is uncertain",
    ):
        run(service)

    stored = envelopes.load("lifecycle-op-0001")
    assert stored.envelope.status is OperationStatus.REGISTRY_COMMITTED
    assert records.record.status is AssetStatus.TRASH
    assert len(audit.events) == 1
    assert len(audit.append_calls) == 1

    result = run(service, at=NOW + timedelta(seconds=2))

    assert result.status is OperationStatus.AUDIT_COMMITTED
    assert len(audit.events) == 1
    assert len(audit.append_calls) == 2
    assert audit.append_calls[0] == audit.append_calls[1]
    assert len(backend.create_calls) == 2
    assert len(backend.delete_calls) == 2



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
