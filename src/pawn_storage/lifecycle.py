"""Guarded asset lifecycle transitions over authoritative registry records."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
import re
from typing import Callable, Iterable, Protocol

from .binary_store import BinaryObjectAbsenceEvidence
from .creator_approval import (
    CreatorApproval, CreatorApprovalError, RegisteredCreatorApprovalVerifier,
    VerifiedCreatorApproval,
)
from .dependency_graph import DependencyGraph, DependencyGraphError
from .mutation_queue import ProjectMutationQueue
from .persistence import (
    GitHubContentsAssetRecordStore,
    RegistrationConflictError,
    RegistrationRemoteError,
)
from .project import ProjectRegistration
from .registry import AssetRecord, AssetStatus

_SAFE_OPERATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")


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


class AssetCreatorApprovalError(AssetLifecycleError):
    """Creator approval is missing, invalid, rejected, or unauthenticated."""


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
    operation_id: str,
    dependency_graph: DependencyGraph | None = None,
    verified_repository_path: str | None = None,
    verified_preview_path: str | None = None,
    verified_creator_approval: VerifiedCreatorApproval | None = None,
    verified_absence_evidence: tuple[BinaryObjectAbsenceEvidence, ...] = (),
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
    if not isinstance(operation_id, str) or not _SAFE_OPERATION_ID.fullmatch(operation_id):
        raise ValueError("operation_id must be an 8-128 character safe identifier")
    if transition_at < record.updated_at:
        raise ValueError("transition_at cannot be earlier than the current record timestamp")
    if target is record.status:
        if record.operation_id == operation_id:
            return record
        raise InvalidAssetTransitionError("asset already has the target status under a different operation ID")

    allowed_transitions = {
        (AssetStatus.ACTIVE, AssetStatus.TRASH),
        (AssetStatus.TRASH, AssetStatus.ACTIVE),
        (AssetStatus.ACTIVE, AssetStatus.PERMANENTLY_DELETED),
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
            operation_id=operation_id,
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
            operation_id=operation_id,
            repository_path=verified_repository_path,
            preview_path=verified_preview_path if record.preview_path is not None else None,
            updated_at=transition_at,
            revision=record.revision + 1,
        )

    if record.status in {AssetStatus.ACTIVE, AssetStatus.TRASH} and target is AssetStatus.PERMANENTLY_DELETED:
        if not isinstance(verified_creator_approval, VerifiedCreatorApproval):
            raise InvalidAssetTransitionError("permanent deletion requires verified registered-creator approval")
        approval = verified_creator_approval.approval
        if (
            approval.project_id != record.project_id
            or approval.asset_id != record.asset_id
            or approval.operation_id != operation_id
            or approval.transition != f"{record.status.value}_to_permanently_deleted"
            or approval.decision.value != "approved"
        ):
            raise InvalidAssetTransitionError("verified creator approval is not bound to this exact asset operation")
        expected_objects = {"original": record.repository_path}
        if record.preview_path is not None:
            expected_objects["preview"] = record.preview_path
        if not isinstance(verified_absence_evidence, tuple) or any(
            not isinstance(item, BinaryObjectAbsenceEvidence) for item in verified_absence_evidence
        ):
            raise InvalidAssetTransitionError(
                "permanent deletion requires typed provider absence evidence for every stored object"
            )
        by_role = {item.role: item for item in verified_absence_evidence}
        if len(by_role) != len(verified_absence_evidence) or set(by_role) != set(expected_objects):
            raise InvalidAssetTransitionError(
                "permanent deletion requires exactly one absence proof per stored original/preview object"
            )
        for role, expected_path in expected_objects.items():
            proof = by_role[role]
            if proof.path != expected_path or proof.result != "absent_verified":
                raise InvalidAssetTransitionError(
                    f"permanent deletion lacks exact verified absence proof for {role}"
                )
            if proof.verified_at < record.updated_at or proof.verified_at > transition_at:
                raise InvalidAssetTransitionError(
                    f"remote absence proof timestamp for {role} is outside the lifecycle operation window"
                )
        if verified_creator_approval.verification_reference == evidence_reference:
            raise InvalidAssetTransitionError("creator approval and remote verification references must be distinct")
        return replace(
            record,
            status=AssetStatus.PERMANENTLY_DELETED,
            operation_id=operation_id,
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
        project_registration: ProjectRegistration | None = None,
        approval_verifier: RegisteredCreatorApprovalVerifier | None = None,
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
        if project_registration is not None and (
            not isinstance(project_registration, ProjectRegistration)
            or project_registration.project_id != project_id
        ):
            raise ValueError("project_registration must match coordinator project_id")
        if approval_verifier is not None and not isinstance(
            approval_verifier, RegisteredCreatorApprovalVerifier
        ):
            raise ValueError("approval_verifier must be a RegisteredCreatorApprovalVerifier")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if not isinstance(commit_message, str) or not commit_message.strip():
            raise ValueError("commit_message must be a non-empty string")
        self.store = store
        self.project_id = project_id
        self.mutation_queue = mutation_queue
        self.dependency_graph_loader = dependency_graph_loader
        self.project_registration = project_registration
        self.approval_verifier = approval_verifier
        self.max_attempts = max_attempts
        self.commit_message = commit_message

    def transition(
        self,
        *,
        target: AssetStatus,
        operation_id: str,
        actor_id: str,
        reason: str,
        transition_at: datetime,
        evidence_reference: str,
        verified_repository_path: str | None = None,
        verified_preview_path: str | None = None,
        creator_approval: CreatorApproval | None = None,
        verified_absence_evidence: tuple[BinaryObjectAbsenceEvidence, ...] = (),
    ) -> AssetLifecycleReceipt:
        if not isinstance(operation_id, str) or not _SAFE_OPERATION_ID.fullmatch(operation_id):
            raise ValueError("operation_id must be an 8-128 character safe identifier")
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
                    if current.operation_id != operation_id:
                        raise AssetLifecycleConflictError(
                            "asset already has the target status under a different operation ID"
                        )
                    return AssetLifecycleReceipt(
                        current, current, actor_id, reason, transition_at, evidence_reference, True
                    )
                verified_creator_approval = None
                if target is AssetStatus.PERMANENTLY_DELETED:
                    if self.project_registration is None or self.approval_verifier is None:
                        raise AssetCreatorApprovalError(
                            "permanent deletion requires trusted project registration and approval verifier"
                        )
                    try:
                        verified_creator_approval = self.approval_verifier.verify(
                            creator_approval,
                            registration=self.project_registration,
                            asset_id=current.asset_id,
                            operation_id=operation_id,
                            transition=f"{current.status.value}_to_permanently_deleted",
                            at=transition_at,
                        )
                    except CreatorApprovalError as exc:
                        raise AssetCreatorApprovalError(str(exc)) from exc
                elif creator_approval is not None:
                    raise AssetCreatorApprovalError("creator approval is not valid for this transition")
                try:
                    dependency_graph = DependencyGraph(tuple(self.dependency_graph_loader()))
                except Exception as exc:
                    raise AssetDependencyCheckError(
                        "could not load and validate the complete current dependency graph; lifecycle change blocked"
                    ) from exc
                updated = transition_asset_record(
                    current, target, actor_id=actor_id, reason=reason,
                    transition_at=transition_at, evidence_reference=evidence_reference,
                    operation_id=operation_id, dependency_graph=dependency_graph,
                    verified_creator_approval=verified_creator_approval,
                    verified_repository_path=verified_repository_path,
                    verified_preview_path=verified_preview_path,
                    verified_absence_evidence=verified_absence_evidence,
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
