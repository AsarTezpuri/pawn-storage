from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from pawn_storage.creator_approval import (
    CreatorApproval, CreatorApprovalDecision, RegisteredCreatorApprovalVerifier,
)
from pawn_storage.dependency_graph import DependencyGraph
from pawn_storage.lifecycle import (
    AssetCreatorApprovalError,
    AssetDependencyCheckError,
    AssetLifecycleConflictError,
    AssetLifecycleCoordinator,
    AssetLifecycleReconciliationRequiredError,
    AssetProjectMismatchError,
    InvalidAssetTransitionError,
    transition_asset_record,
)
from pawn_storage.mutation_queue import ProjectMutationQueue
from pawn_storage.persistence import RegistrationConflictError, RegistrationRemoteError
from pawn_storage.project import CreatorIdentity, ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy
from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DependencyReference, DuplicateMetadata,
)


NOW = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)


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


class AcceptingProofVerifier:
    def verify(self, approval):
        return True


def make_approval(record, operation_id="lifecycle-op-0001", *, identity=None, integrity_reference="approval-proof-1"):
    return CreatorApproval(
        approval_id="approval-0001", project_id=record.project_id,
        asset_id=record.asset_id, operation_id=operation_id,
        transition="trash_to_permanently_deleted",
        approver_identity=identity or CreatorIdentity("https://identity.example", "creator-001"),
        decision=CreatorApprovalDecision.APPROVED, approved_at=NOW,
        scope="exact_asset_operation", integrity_reference=integrity_reference,
    )


def absence_evidence(role, path):
    from pawn_storage.binary_store import BinaryObjectAbsenceEvidence
    return BinaryObjectAbsenceEvidence(
        role=role, provider_id="github:AsarTezpuri/TS-assets@main", path=path,
        result="absent_verified",
        verification_method="authenticated_repository_access_then_exact_contents_lookup",
        verified_at=NOW + timedelta(seconds=1),
        provider_response_reference=f"gh-request-{role}-404",
    )


def make_verified_approval(record, operation_id="lifecycle-op-0001", *, integrity_reference="approval-proof-1"):
    verifier = RegisteredCreatorApprovalVerifier(AcceptingProofVerifier())
    return verifier.verify(
        make_approval(record, operation_id, integrity_reference=integrity_reference),
        registration=make_registration(), asset_id=record.asset_id,
        operation_id=operation_id, transition="trash_to_permanently_deleted",
        at=NOW + timedelta(seconds=1),
    )


def make_record(**changes):
    values = dict(
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
        project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"),
        purpose_code="bg",
        file_type_code="img",
        original_filename="moonlit-village.webp",
        stored_filename="ts-th.fu.mo.ni-bg-img-2912.0001.webp",
        mime_type="image/webp",
        extension=".webp",
        size_bytes=2481930,
        sha256="a" * 64,
        uploaded_at=NOW,
        upload_date_local=date(2026, 12, 29),
        repository_path="assets/2026/12/29/asset.webp",
        preview_path="previews/2026/12/29/asset.webp",
        preview_size_bytes=128,
        preview_sha256="c" * 64,
        status=AssetStatus.ACTIVE,
        operation_id="upload-op-1",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        duplicate=DuplicateMetadata(),
        dependencies=(DependencyReference("informational", "scene-1"),),
    )
    values.update(changes)
    return AssetRecord(**values)


class MemoryStore:
    def __init__(self, record):
        self.record = record
        self.sha = "sha-1"
        self.failure = None
        self.update_calls = 0

    def load(self):
        if self.record is None:
            return None
        return SimpleNamespace(record=self.record, blob_sha=self.sha)

    def update(self, record, *, expected_sha, message):
        self.update_calls += 1
        if self.failure == "conflict":
            self.failure = None
            self.sha = "sha-concurrent"
            raise RegistrationConflictError("stale sha")
        if expected_sha != self.sha:
            raise RegistrationConflictError("stale sha")
        if self.failure == "ambiguous-no-write":
            self.failure = None
            raise RegistrationRemoteError("write outcome unknown")
        self.record = record
        self.sha = f"sha-{self.update_calls + 1}"
        if self.failure == "ambiguous":
            self.failure = None
            raise RegistrationRemoteError("response lost")
        return self.sha


def coordinator(record=None, *, project_id="talesmith", max_attempts=3):
    store = MemoryStore(record or make_record())
    queue = ProjectMutationQueue()
    service = AssetLifecycleCoordinator(
        store, project_id=project_id, mutation_queue=queue,
        dependency_graph_loader=lambda: [store.record] if store.record is not None else [],
        project_registration=make_registration(),
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptingProofVerifier()),
        max_attempts=max_attempts,
    )
    return service, store, queue


def test_active_to_trash_requires_dependency_check_and_verified_paths():
    record = make_record()
    with pytest.raises(InvalidAssetTransitionError, match="dependency"):
        transition_asset_record(
            record, AssetStatus.TRASH, actor_id="creator", reason="unused",
            operation_id="lifecycle-op-0001", transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp", verified_preview_path="trash/preview.webp",
        )
    trashed = transition_asset_record(
        record, AssetStatus.TRASH, actor_id="creator", reason="no longer needed",
        operation_id="lifecycle-op-0001", transition_at=NOW + timedelta(seconds=1), evidence_reference="dependency-review-1",
        dependency_graph=DependencyGraph([record]), verified_repository_path="trash/asset.webp",
        verified_preview_path="trash/preview.webp",
    )
    assert trashed.status is AssetStatus.TRASH
    assert trashed.repository_path == "trash/asset.webp"
    assert trashed.preview_path == "trash/preview.webp"
    assert trashed.revision == 2


def test_trash_and_restore_require_verified_original_and_preview_paths():
    trashed = make_record(
        status=AssetStatus.TRASH,
        repository_path="trash/asset.webp",
        preview_path="trash/preview.webp",
    )
    with pytest.raises(InvalidAssetTransitionError, match="preview destination"):
        transition_asset_record(
            trashed, AssetStatus.ACTIVE, actor_id="creator", reason="restore",
            operation_id="lifecycle-op-0001", transition_at=NOW + timedelta(seconds=1), evidence_reference="restore-review",
            dependency_graph=DependencyGraph([trashed]), verified_repository_path="assets/restored.webp",
        )
    restored = transition_asset_record(
        trashed, AssetStatus.ACTIVE, actor_id="creator", reason="restore",
        operation_id="lifecycle-op-0001", transition_at=NOW + timedelta(seconds=1), evidence_reference="restore-review",
        dependency_graph=DependencyGraph([trashed]), verified_repository_path="assets/restored.webp",
        verified_preview_path="previews/restored.webp",
    )
    assert restored.status is AssetStatus.ACTIVE
    assert restored.repository_path == "assets/restored.webp"
    assert restored.preview_path == "previews/restored.webp"


def test_permanent_delete_requires_creator_approval_and_verified_absence_of_all_files():
    trashed = make_record(
        status=AssetStatus.TRASH,
        repository_path="trash/asset.webp",
        preview_path="trash/preview.webp",
    )
    common = dict(
        actor_id="creator", reason="creator-approved cleanup",
        operation_id="lifecycle-op-0001", transition_at=NOW + timedelta(seconds=1), evidence_reference="remote-check-42",
        verified_creator_approval=make_verified_approval(trashed),
    )
    with pytest.raises(InvalidAssetTransitionError, match="exactly one absence proof"):
        transition_asset_record(
            trashed, AssetStatus.PERMANENTLY_DELETED,
            dependency_graph=DependencyGraph([trashed]),
            verified_absence_evidence=(absence_evidence("original", "trash/asset.webp"),),
            **common,
        )
    deleted = transition_asset_record(
        trashed, AssetStatus.PERMANENTLY_DELETED,
        dependency_graph=DependencyGraph([trashed]),
        verified_absence_evidence=(
            absence_evidence("original", "trash/asset.webp"),
            absence_evidence("preview", "trash/preview.webp"),
        ),
        **common,
    )
    assert deleted.status is AssetStatus.PERMANENTLY_DELETED
    assert deleted.asset_id == trashed.asset_id
    assert deleted.repository_path == trashed.repository_path
    assert deleted.revision == trashed.revision + 1


@pytest.mark.parametrize("source,target", [
    (AssetStatus.ACTIVE, AssetStatus.PERMANENTLY_DELETED),
    (AssetStatus.PERMANENTLY_DELETED, AssetStatus.ACTIVE),
    (AssetStatus.PERMANENTLY_DELETED, AssetStatus.TRASH),
])
def test_illegal_lifecycle_transitions_are_rejected(source, target):
    record = make_record(status=source)
    with pytest.raises(InvalidAssetTransitionError):
        transition_asset_record(
            record, target, actor_id="creator", reason="test",
            operation_id="lifecycle-op-0001",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="evidence",
        )


def test_permanent_delete_requires_distinct_creator_and_remote_evidence():
    trashed = make_record(status=AssetStatus.TRASH)
    with pytest.raises(InvalidAssetTransitionError, match="distinct"):
        transition_asset_record(
            trashed, AssetStatus.PERMANENTLY_DELETED,
            actor_id="creator", reason="approved", operation_id="lifecycle-op-0001",
            transition_at=NOW + timedelta(seconds=1),
            evidence_reference="same-ref",
            verified_creator_approval=make_verified_approval(trashed, integrity_reference="same-ref"),
            dependency_graph=DependencyGraph([trashed]),
            verified_absence_evidence=(
                absence_evidence("original", trashed.repository_path),
                absence_evidence("preview", trashed.preview_path),
            ),
        )




def test_coordinator_requires_exact_registered_creator_approval_for_permanent_delete():
    trashed = make_record(
        status=AssetStatus.TRASH, repository_path="trash/asset.webp",
        preview_path="trash/preview.webp",
    )
    service, store, _ = coordinator(trashed)
    with pytest.raises(AssetCreatorApprovalError, match="CreatorApproval"):
        service.transition(
            target=AssetStatus.PERMANENTLY_DELETED, operation_id="lifecycle-op-0001",
            actor_id="host", reason="cleanup", transition_at=NOW + timedelta(seconds=1),
            evidence_reference="remote-proof-1",
            verified_absence_evidence=(
                absence_evidence("original", trashed.repository_path),
                absence_evidence("preview", trashed.preview_path),
            ),
        )
    wrong_creator = make_approval(
        trashed, identity=CreatorIdentity("https://identity.example", "not-the-creator")
    )
    with pytest.raises(AssetCreatorApprovalError, match="registered creator"):
        service.transition(
            target=AssetStatus.PERMANENTLY_DELETED, operation_id="lifecycle-op-0001",
            actor_id="host", reason="cleanup", transition_at=NOW + timedelta(seconds=1),
            evidence_reference="remote-proof-1", creator_approval=wrong_creator,
            verified_absence_evidence=(
                absence_evidence("original", trashed.repository_path),
                absence_evidence("preview", trashed.preview_path),
            ),
        )
    approval = make_approval(trashed)
    result = service.transition(
        target=AssetStatus.PERMANENTLY_DELETED, operation_id="lifecycle-op-0001",
        actor_id="host", reason="cleanup", transition_at=NOW + timedelta(seconds=1),
        evidence_reference="remote-proof-1", creator_approval=approval,
        verified_absence_evidence=(
            absence_evidence("original", trashed.repository_path),
            absence_evidence("preview", trashed.preview_path),
        ),
    )
    assert result.current_record.status is AssetStatus.PERMANENTLY_DELETED
    assert result.current_record.operation_id == "lifecycle-op-0001"
    assert store.record == result.current_record


def test_coordinator_fails_closed_when_dependency_snapshot_cannot_be_loaded():
    store = MemoryStore(make_record())
    service = AssetLifecycleCoordinator(
        store, project_id="talesmith", mutation_queue=ProjectMutationQueue(),
        dependency_graph_loader=lambda: (_ for _ in ()).throw(RuntimeError("catalog unavailable")),
    )
    with pytest.raises(AssetDependencyCheckError, match="complete current dependency graph"):
        service.transition(
            target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="archive",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp",
            verified_preview_path="trash/preview.webp",
        )
    assert store.update_calls == 0


def test_coordinator_serializes_and_persists_under_project_queue():
    service, store, queue = coordinator()
    result = service.transition(
        target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="archive",
        transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
        verified_repository_path="trash/asset.webp",
        verified_preview_path="trash/preview.webp",
    )
    assert result.previous_record.status is AssetStatus.ACTIVE
    assert result.current_record.status is AssetStatus.TRASH
    assert store.record == result.current_record
    assert queue._projects == {}


def test_ambiguous_remote_write_is_reconciled_by_reading_committed_record():
    service, store, _ = coordinator()
    store.failure = "ambiguous"
    result = service.transition(
        target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="archive",
        transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
        verified_repository_path="trash/asset.webp",
        verified_preview_path="trash/preview.webp",
    )
    assert result.already_applied is True
    assert result.current_record.status is AssetStatus.TRASH


def test_sha_conflict_reloads_and_retries_without_losing_record():
    service, store, _ = coordinator()
    store.failure = "conflict"
    result = service.transition(
        target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="archive",
        transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
        verified_repository_path="trash/asset.webp",
        verified_preview_path="trash/preview.webp",
    )
    assert result.current_record.status is AssetStatus.TRASH
    assert store.update_calls == 2


def test_foreign_project_record_is_rejected():
    service, _, _ = coordinator(make_record(project_id="other-project"))
    with pytest.raises(AssetProjectMismatchError):
        service.transition(
            target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="archive",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp",
            verified_preview_path="trash/preview.webp",
        )


def test_already_applied_transition_is_idempotent():
    trashed = make_record(
        status=AssetStatus.TRASH, repository_path="trash/asset.webp",
        preview_path="trash/preview.webp", operation_id="lifecycle-op-0001", revision=2,
        updated_at=NOW + timedelta(seconds=1),
    )
    service, store, _ = coordinator(trashed)
    result = service.transition(
        target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="retry",
        transition_at=NOW + timedelta(seconds=2), evidence_reference="retry-review",
    )
    assert result.already_applied is True
    assert store.update_calls == 0


def test_retry_exhaustion_and_remote_uncertainty_are_typed():
    service, store, _ = coordinator(max_attempts=1)
    store.failure = "conflict"
    with pytest.raises(AssetLifecycleConflictError):
        service.transition(
            target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="archive",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp",
            verified_preview_path="trash/preview.webp",
        )

    class UnreadableStore(MemoryStore):
        def load(self):
            raise RegistrationRemoteError("cannot read current state")

    store2 = MemoryStore(make_record())
    store2.failure = "ambiguous-no-write"
    uncertain = AssetLifecycleCoordinator(
        store2, project_id="talesmith", mutation_queue=ProjectMutationQueue(),
        dependency_graph_loader=lambda: [store2.record] if store2.record is not None else [],
    )
    with pytest.raises(AssetLifecycleReconciliationRequiredError):
        uncertain.transition(
            target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="archive",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp",
            verified_preview_path="trash/preview.webp",
        )

    unreadable = UnreadableStore(make_record())
    unsafe = AssetLifecycleCoordinator(
        unreadable, project_id="talesmith", mutation_queue=ProjectMutationQueue(),
        dependency_graph_loader=lambda: [unreadable.record] if unreadable.record is not None else [],
    )
    with pytest.raises(RegistrationRemoteError):
        unsafe.transition(
            target=AssetStatus.TRASH, operation_id="lifecycle-op-0001", actor_id="creator", reason="archive",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp",
            verified_preview_path="trash/preview.webp",
        )



def test_active_asset_can_be_permanently_deleted_with_exact_creator_approval_and_absence_proofs():
    active = make_record(status=AssetStatus.ACTIVE)
    operation_id = "lifecycle-op-0001"
    transition = "active_to_permanently_deleted"
    approval = CreatorApproval(
        approval_id="approval-active-delete", project_id=active.project_id,
        asset_id=active.asset_id, operation_id=operation_id,
        transition=transition,
        approver_identity=CreatorIdentity("https://identity.example", "creator-001"),
        decision=CreatorApprovalDecision.APPROVED, approved_at=NOW,
        scope="exact_asset_operation", integrity_reference="approval-proof-active-delete",
    )
    verified = RegisteredCreatorApprovalVerifier(AcceptingProofVerifier()).verify(
        approval, registration=make_registration(), asset_id=active.asset_id,
        operation_id=operation_id, transition=transition,
        at=NOW + timedelta(seconds=1),
    )
    deleted = transition_asset_record(
        active, AssetStatus.PERMANENTLY_DELETED,
        actor_id="trusted-host", reason="creator-approved direct cleanup",
        operation_id=operation_id, transition_at=NOW + timedelta(seconds=2),
        evidence_reference="remote-absence-active-delete",
        dependency_graph=DependencyGraph([active]),
        verified_creator_approval=verified,
        verified_absence_evidence=(
            absence_evidence("original", active.repository_path),
            absence_evidence("preview", active.preview_path),
        ),
    )
    assert deleted.status is AssetStatus.PERMANENTLY_DELETED
    assert deleted.operation_id == operation_id
    assert deleted.revision == active.revision + 1
