from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from pawn_storage.dependency_graph import DependencyGraph
from pawn_storage.lifecycle import (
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
from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DependencyReference, DuplicateMetadata,
)


NOW = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)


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
        max_attempts=max_attempts,
    )
    return service, store, queue


def test_active_to_trash_requires_dependency_check_and_verified_paths():
    record = make_record()
    with pytest.raises(InvalidAssetTransitionError, match="dependency"):
        transition_asset_record(
            record, AssetStatus.TRASH, actor_id="creator", reason="unused",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp", verified_preview_path="trash/preview.webp",
        )
    trashed = transition_asset_record(
        record, AssetStatus.TRASH, actor_id="creator", reason="no longer needed",
        transition_at=NOW + timedelta(seconds=1), evidence_reference="dependency-review-1",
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
            transition_at=NOW + timedelta(seconds=1), evidence_reference="restore-review",
            dependency_graph=DependencyGraph([trashed]), verified_repository_path="assets/restored.webp",
        )
    restored = transition_asset_record(
        trashed, AssetStatus.ACTIVE, actor_id="creator", reason="restore",
        transition_at=NOW + timedelta(seconds=1), evidence_reference="restore-review",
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
        transition_at=NOW + timedelta(seconds=1), evidence_reference="remote-check-42",
        creator_approval_id="approval-17",
    )
    with pytest.raises(InvalidAssetTransitionError, match="remote absence"):
        transition_asset_record(
            trashed, AssetStatus.PERMANENTLY_DELETED,
            dependency_graph=DependencyGraph([trashed]), verified_absent_paths=("trash/asset.webp",), **common,
        )
    deleted = transition_asset_record(
        trashed, AssetStatus.PERMANENTLY_DELETED,
        dependency_graph=DependencyGraph([trashed]), verified_absent_paths=("trash/asset.webp", "trash/preview.webp"), **common,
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
            transition_at=NOW + timedelta(seconds=1), evidence_reference="evidence",
        )


def test_permanent_delete_requires_distinct_creator_and_remote_evidence():
    trashed = make_record(status=AssetStatus.TRASH)
    with pytest.raises(InvalidAssetTransitionError, match="distinct"):
        transition_asset_record(
            trashed, AssetStatus.PERMANENTLY_DELETED,
            actor_id="creator", reason="approved", transition_at=NOW + timedelta(seconds=1),
            evidence_reference="same-ref", creator_approval_id="same-ref",
            dependency_graph=DependencyGraph([trashed]),
            verified_absent_paths=(trashed.repository_path, trashed.preview_path),
        )



def test_coordinator_fails_closed_when_dependency_snapshot_cannot_be_loaded():
    store = MemoryStore(make_record())
    service = AssetLifecycleCoordinator(
        store, project_id="talesmith", mutation_queue=ProjectMutationQueue(),
        dependency_graph_loader=lambda: (_ for _ in ()).throw(RuntimeError("catalog unavailable")),
    )
    with pytest.raises(AssetDependencyCheckError, match="complete current dependency graph"):
        service.transition(
            target=AssetStatus.TRASH, actor_id="creator", reason="archive",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp",
            verified_preview_path="trash/preview.webp",
        )
    assert store.update_calls == 0


def test_coordinator_serializes_and_persists_under_project_queue():
    service, store, queue = coordinator()
    result = service.transition(
        target=AssetStatus.TRASH, actor_id="creator", reason="archive",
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
        target=AssetStatus.TRASH, actor_id="creator", reason="archive",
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
        target=AssetStatus.TRASH, actor_id="creator", reason="archive",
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
            target=AssetStatus.TRASH, actor_id="creator", reason="archive",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp",
            verified_preview_path="trash/preview.webp",
        )


def test_already_applied_transition_is_idempotent():
    trashed = make_record(
        status=AssetStatus.TRASH, repository_path="trash/asset.webp",
        preview_path="trash/preview.webp", revision=2,
        updated_at=NOW + timedelta(seconds=1),
    )
    service, store, _ = coordinator(trashed)
    result = service.transition(
        target=AssetStatus.TRASH, actor_id="creator", reason="retry",
        transition_at=NOW + timedelta(seconds=2), evidence_reference="retry-review",
    )
    assert result.already_applied is True
    assert store.update_calls == 0


def test_retry_exhaustion_and_remote_uncertainty_are_typed():
    service, store, _ = coordinator(max_attempts=1)
    store.failure = "conflict"
    with pytest.raises(AssetLifecycleConflictError):
        service.transition(
            target=AssetStatus.TRASH, actor_id="creator", reason="archive",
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
            target=AssetStatus.TRASH, actor_id="creator", reason="archive",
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
            target=AssetStatus.TRASH, actor_id="creator", reason="archive",
            transition_at=NOW + timedelta(seconds=1), evidence_reference="review-1",
            verified_repository_path="trash/asset.webp",
            verified_preview_path="trash/preview.webp",
        )
