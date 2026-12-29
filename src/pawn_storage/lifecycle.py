"""Guarded asset lifecycle transitions over authoritative registry records."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Callable, Iterable, Protocol

from .dependency_graph import DependencyGraph, DependencyGraphError
from .mutation_queue import ProjectMutationQueue
from .persistence import (
    GitHubContentsAssetRecordStore,
    RegistrationConflictError,
    RegistrationRemoteError,
)
from .registry import AssetRecord, AssetStatus


class AssetLifecycleError(Exception):
    """Base class for asset lifecycle failures."""


class AssetRecordNotFoundError(AssetLifecycleError):
    """The authoritative asset record does not exist."""


class AssetProjectMismatchError(AssetLifecycleError):
    """The loaded asset record belongs to another project."""


class InvalidAssetTransitionError(AssetLifecycleError):
    """The requested lifecycle transition is not permitted."""


class AssetLifecycleConflictError(AssetLifecycleError):
    """A conflicting registry update could not be safely rebased."""


class AssetLifecycleReconciliationRequiredError(AssetLifecycleError):
    """A remote write outcome remains uncertain and requires reconciliation."""


class AssetDependencyCheckError(AssetLifecycleError):
    """The current complete dependency graph could not be loaded or validated."""


@dataclass(frozen=True, slots=True)
class AssetLifecycleReceipt:
    previous_record: AssetRecord
    current_record: AssetRecord
    actor_id: str
    reason: str
    transition_at: datetime
    evidence_reference: str
    already_applied: bool = False


class AssetRecordStore(Protocol):
    def load(self) -> object | None: ...
    def update(self, record: AssetRecord, *, expected_sha: str, message: str) -> str: ...


def transition_asset_record(
    record: AssetRecord,
    target: AssetStatus,
    *,
    actor_id: str,
    reason: str,
    transition_at: datetime,
    evidence_reference: str,
    dependency_graph: DependencyGraph | None = None,
    verified_repository_path: str | None = None,
    verified_preview_path: str | None = None,
    creator_approval_id: str | None = None,
    verified_absent_paths: tuple[str, ...] = (),
) -> AssetRecord:
    """Return a validated next record; never performs remote file operations."""
    if not isinstance(record, AssetRecord):
        raise ValueError("record must be an AssetRecord")
    if not isinstance(target, AssetStatus):
        raise ValueError("target must be an AssetStatus")
    for name, value in (
        ("actor_id", actor_id),
        ("reason", reason),
        ("evidence_reference", evidence_reference),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
    if not isinstance(transition_at, datetime) or transition_at.tzinfo is None or transition_at.utcoffset() is None:
        raise ValueError("transition_at must be timezone-aware")
    if transition_at < record.updated_at:
        raise ValueError("transition_at cannot be earlier than the current record timestamp")
    if target is record.status:
        return record

    allowed_transitions = {
        (AssetStatus.ACTIVE, AssetStatus.TRASH),
        (AssetStatus.TRASH, AssetStatus.ACTIVE),
        (AssetStatus.TRASH, AssetStatus.PERMANENTLY_DELETED),
    }
    if (record.status, target) not in allowed_transitions:
        raise InvalidAssetTransitionError(
            f"transition from {record.status.value} to {target.value} is not permitted"
        )
    if not isinstance(dependency_graph, DependencyGraph):
        raise InvalidAssetTransitionError("every lifecycle transition requires a current dependency graph")
    try:
        dependency_graph.assert_transition_allowed(record.asset_id, expected_record=record)
    except DependencyGraphError as exc:
        raise InvalidAssetTransitionError(str(exc)) from exc

    if record.status is AssetStatus.ACTIVE and target is AssetStatus.TRASH:
        if not isinstance(verified_repository_path, str) or not verified_repository_path.strip():
            raise InvalidAssetTransitionError("Trash transition requires a verified destination path")
        if record.preview_path is not None and (
            not isinstance(verified_preview_path, str) or not verified_preview_path.strip()
        ):
            raise InvalidAssetTransitionError("Trash transition requires a verified preview destination")
        return replace(
            record,
            status=AssetStatus.TRASH,
            repository_path=verified_repository_path,
            preview_path=verified_preview_path if record.preview_path is not None else None,
            updated_at=transition_at,
            revision=record.revision + 1,
        )

    if record.status is AssetStatus.TRASH and target is AssetStatus.ACTIVE:
        if not isinstance(verified_repository_path, str) or not verified_repository_path.strip():
            raise InvalidAssetTransitionError("restore requires a verified active destination path")
        if record.preview_path is not None and (
            not isinstance(verified_preview_path, str) or not verified_preview_path.strip()
        ):
            raise InvalidAssetTransitionError("restore requires a verified preview destination")
        return replace(
            record,
            status=AssetStatus.ACTIVE,
            repository_path=verified_repository_path,
            preview_path=verified_preview_path if record.preview_path is not None else None,
            updated_at=transition_at,
            revision=record.revision + 1,
        )

    if record.status is AssetStatus.TRASH and target is AssetStatus.PERMANENTLY_DELETED:
        if not isinstance(creator_approval_id, str) or not creator_approval_id.strip():
            raise InvalidAssetTransitionError("permanent deletion requires explicit creator approval")
        if not isinstance(verified_absent_paths, tuple) or any(
            not isinstance(path, str) or not path.strip() for path in verified_absent_paths
        ):
            raise InvalidAssetTransitionError("verified_absent_paths must be a tuple of repository paths")
        required_paths = {record.repository_path}
        if record.preview_path is not None:
            required_paths.add(record.preview_path)
        if not required_paths.issubset(set(verified_absent_paths)):
            raise InvalidAssetTransitionError("remote absence must be verified for the original and stored preview")
        if creator_approval_id == evidence_reference:
            # Approval identity and remote verification evidence are distinct evidence sources.
            raise InvalidAssetTransitionError("creator approval and remote verification references must be distinct")
        return replace(
            record,
            status=AssetStatus.PERMANENTLY_DELETED,
            updated_at=transition_at,
            revision=record.revision + 1,
        )

    raise InvalidAssetTransitionError(
        f"transition from {record.status.value} to {target.value} is not permitted"
    )


class AssetLifecycleCoordinator:
    """Persist lifecycle metadata under the per-project mutation queue.

    File moves/deletes happen in a separate verified operation. This coordinator
    records the resulting paths/status only after the caller supplies evidence.
    """

    def __init__(
        self,
        store: GitHubContentsAssetRecordStore,
        *,
        project_id: str,
        mutation_queue: ProjectMutationQueue,
        dependency_graph_loader: Callable[[], Iterable[AssetRecord]],
        max_attempts: int = 3,
        commit_message: str = "Update asset lifecycle",
    ) -> None:
        if store is None or not callable(getattr(store, "load", None)) or not callable(getattr(store, "update", None)):
            raise ValueError("store must provide load and update methods")
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id must be a non-empty string")
        if not isinstance(mutation_queue, ProjectMutationQueue):
            raise ValueError("mutation_queue must be a ProjectMutationQueue")
        if not callable(dependency_graph_loader):
            raise ValueError("dependency_graph_loader must return the current complete project record set")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if not isinstance(commit_message, str) or not commit_message.strip():
            raise ValueError("commit_message must be a non-empty string")
        self.store = store
        self.project_id = project_id
        self.mutation_queue = mutation_queue
        self.dependency_graph_loader = dependency_graph_loader
        self.max_attempts = max_attempts
        self.commit_message = commit_message

    def transition(
        self,
        *,
        target: AssetStatus,
        actor_id: str,
        reason: str,
        transition_at: datetime,
        evidence_reference: str,
        verified_repository_path: str | None = None,
        verified_preview_path: str | None = None,
        creator_approval_id: str | None = None,
        verified_absent_paths: tuple[str, ...] = (),
    ) -> AssetLifecycleReceipt:
        with self.mutation_queue.hold(self.project_id):
            last_conflict: Exception | None = None
            for _ in range(self.max_attempts):
                stored = self.store.load()
                if stored is None:
                    raise AssetRecordNotFoundError("asset record does not exist")
                current = stored.record
                if current.project_id != self.project_id:
                    raise AssetProjectMismatchError("asset record belongs to another project")
                if current.status is target:
                    return AssetLifecycleReceipt(
                        current, current, actor_id, reason, transition_at, evidence_reference, True
                    )
                try:
                    dependency_graph = DependencyGraph(tuple(self.dependency_graph_loader()))
                except Exception as exc:
                    raise AssetDependencyCheckError(
                        "could not load and validate the complete current dependency graph; lifecycle change blocked"
                    ) from exc
                updated = transition_asset_record(
                    current, target, actor_id=actor_id, reason=reason,
                    transition_at=transition_at, evidence_reference=evidence_reference,
                    dependency_graph=dependency_graph,
                    verified_repository_path=verified_repository_path,
                    verified_preview_path=verified_preview_path,
                    creator_approval_id=creator_approval_id,
                    verified_absent_paths=verified_absent_paths,
                )
                try:
                    self.store.update(
                        updated, expected_sha=stored.blob_sha, message=self.commit_message
                    )
                    return AssetLifecycleReceipt(
                        current, updated, actor_id, reason, transition_at, evidence_reference
                    )
                except RegistrationConflictError as exc:
                    last_conflict = exc
                    try:
                        latest = self.store.load()
                    except Exception as read_error:
                        raise AssetLifecycleReconciliationRequiredError(
                            "could not reload the asset after a SHA conflict"
                        ) from read_error
                    if latest is None:
                        raise AssetRecordNotFoundError("asset record disappeared during transition") from exc
                    if latest.record.project_id != self.project_id:
                        raise AssetProjectMismatchError("asset record belongs to another project") from exc
                    if latest.record == updated:
                        return AssetLifecycleReceipt(
                            current, latest.record, actor_id, reason, transition_at, evidence_reference, True
                        )
                    if latest.record.status is not current.status:
                        raise AssetLifecycleConflictError(
                            "asset lifecycle changed concurrently; review the latest record"
                        ) from exc
                    # A metadata-only concurrent edit is preserved by reloading on the next iteration.
                    continue
                except RegistrationRemoteError as exc:
                    try:
                        latest = self.store.load()
                    except Exception as read_error:
                        raise AssetLifecycleReconciliationRequiredError(
                            "remote write and follow-up read are both uncertain"
                        ) from read_error
                    if latest is not None and latest.record == updated:
                        return AssetLifecycleReceipt(
                            current, latest.record, actor_id, reason, transition_at, evidence_reference, True
                        )
                    raise AssetLifecycleReconciliationRequiredError(
                        "remote lifecycle update outcome is uncertain; reconcile before retrying"
                    ) from exc
            raise AssetLifecycleConflictError(
                "could not update asset lifecycle after bounded SHA-conflict retries"
            ) from last_conflict
