"""Recoverable trusted-host lifecycle orchestration across binaries, registry and audit."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
from typing import Callable, Iterable, Protocol

from .audit import AuditEventStoreError
from .binary_store import BinaryObjectAbsenceEvidence
from .creator_approval import (
    CreatorApproval, CreatorApprovalError, RegisteredCreatorApprovalVerifier,
)
from .dependency_graph import DependencyGraph
from .host_auth import AuthenticatedHostActor, HostActorAuthenticationError
from .lifecycle import (
    AssetLifecycleReceipt, AssetProjectMismatchError,
    AssetRecordNotFoundError, InvalidAssetTransitionError,
    transition_asset_record,
)
from .lifecycle_audit import record_lifecycle_audit
from .lifecycle_evidence import (
    LifecycleObjectEvidence, LifecycleOperationEvidence,
    calculate_lifecycle_request_fingerprint,
)
from .lifecycle_objects import LifecycleObjectExecutor
from .mutation_queue import ProjectMutationQueue
from .operation_envelope import (
    OperationEnvelope, OperationStatus, StoredOperationEnvelope,
)
from .persistence import RegistrationConflictError, RegistrationRemoteError
from .project import ProjectRegistration
from .registry import AssetRecord, AssetStatus


class LifecycleOperationError(RuntimeError):
    """Base class for lifecycle operation orchestration failures."""


class LifecycleOperationConflictError(LifecycleOperationError):
    """The operation ID or expected registry revision conflicts with stored state."""


class LifecycleOperationReconciliationRequiredError(LifecycleOperationError):
    """The operation has an uncertain side effect and must be reconciled explicitly."""


class OperationEnvelopeStore(Protocol):
    def load(self, operation_id: str) -> StoredOperationEnvelope | None: ...
    def create(self, envelope: OperationEnvelope, *, message: str) -> StoredOperationEnvelope: ...
    def update(
        self, envelope: OperationEnvelope, *, expected_sha: str, message: str
    ) -> StoredOperationEnvelope: ...


class LifecycleRecordStore(Protocol):
    def load(self) -> object | None: ...
    def update(self, record: AssetRecord, *, expected_sha: str, message: str) -> str: ...


class LifecycleAuditStore(Protocol):
    def append(self, event: object, *, message: str = "Append audit event") -> object: ...


@dataclass(frozen=True, slots=True)
class LifecycleOperationResult:
    operation_id: str
    asset_id: str
    status: OperationStatus
    record: AssetRecord
    already_completed: bool = False


class LifecycleOperationCoordinator:
    """Execute one asset lifecycle operation under a full project mutation lease.

    Remote binary operations are individually idempotent and verified. Durable
    envelope checkpoints make cross-store progress recoverable, but this class
    deliberately does not claim a distributed transaction or multi-host lock.
    """

    @staticmethod
    def _assert_project_store_binding(name: str, store: object, registration: ProjectRegistration) -> None:
        """Fail closed when a lifecycle adapter targets another project repository."""
        expected = {
            "owner": registration.repository_owner,
            "repository": registration.repository_name,
            "branch": registration.default_branch,
        }
        for attribute, value in expected.items():
            if getattr(store, attribute, None) != value:
                raise ValueError(
                    f"{name} {attribute} does not match trusted project registration"
                )

    @staticmethod
    def _assert_registered_path(name: str, path: object, registration: ProjectRegistration) -> None:
        """Reject unsafe paths and paths outside the registered project roots."""
        if (
            not isinstance(path, str) or not path or path.startswith("/")
            or "\\" in path or "\x00" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or path.split("/")[0].lower() == ".git"
        ):
            raise ValueError(f"{name} must be a safe repository-relative POSIX path")
        if not any(
            path == root or path.startswith(root.rstrip("/") + "/")
            for root in registration.required_paths
        ):
            raise ValueError(f"{name} is outside the project's registered required paths")

    @classmethod
    def _assert_project_store_path_binding(
        cls, name: str, store: object, attribute: str, registration: ProjectRegistration
    ) -> None:
        path = getattr(store, attribute, None)
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"{name} must expose its repository-relative {attribute}")
        cls._assert_registered_path(f"{name} {attribute}", path, registration)

    def __init__(
        self,
        *,
        project_id: str,
        record_store: LifecycleRecordStore,
        envelope_store: OperationEnvelopeStore,
        object_executor: LifecycleObjectExecutor,
        audit_store: LifecycleAuditStore,
        mutation_queue: ProjectMutationQueue,
        dependency_graph_loader: Callable[[], Iterable[AssetRecord]],
        destination_path_resolver: Callable[[AssetRecord, AssetStatus, str], str],
        project_registration: ProjectRegistration | None = None,
        approval_verifier: RegisteredCreatorApprovalVerifier | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id must be a non-empty string")
        for name, obj, methods in (
            ("record_store", record_store, ("load", "update")),
            ("envelope_store", envelope_store, ("load", "create", "update")),
            ("audit_store", audit_store, ("append",)),
        ):
            if obj is None or any(not callable(getattr(obj, method, None)) for method in methods):
                raise ValueError(f"{name} does not implement its required store contract")
        if not isinstance(object_executor, LifecycleObjectExecutor):
            raise ValueError("object_executor must be a LifecycleObjectExecutor")
        if not isinstance(mutation_queue, ProjectMutationQueue):
            raise ValueError("mutation_queue must be a ProjectMutationQueue")
        if not callable(dependency_graph_loader) or not callable(destination_path_resolver):
            raise ValueError("dependency_graph_loader and destination_path_resolver must be callable")
        if project_registration is not None and (
            not isinstance(project_registration, ProjectRegistration)
            or project_registration.project_id != project_id
        ):
            raise ValueError("project_registration must match project_id")
        if approval_verifier is not None and not isinstance(
            approval_verifier, RegisteredCreatorApprovalVerifier
        ):
            raise ValueError("approval_verifier must be a RegisteredCreatorApprovalVerifier")
        if project_registration is not None:
            self._assert_project_store_binding("record_store", record_store, project_registration)
            self._assert_project_store_binding("envelope_store", envelope_store, project_registration)
            self._assert_project_store_binding(
                "binary backend", object_executor.backend, project_registration
            )
            self._assert_project_store_binding("audit_store", audit_store, project_registration)
            self._assert_project_store_path_binding(
                "record_store", record_store, "path", project_registration
            )
            self._assert_project_store_path_binding(
                "envelope_store", envelope_store, "root", project_registration
            )
            self._assert_project_store_path_binding(
                "audit_store", audit_store, "root", project_registration
            )
        self.project_id = project_id
        self.record_store = record_store
        self.envelope_store = envelope_store
        self.object_executor = object_executor
        self.audit_store = audit_store
        self.mutation_queue = mutation_queue
        self.dependency_graph_loader = dependency_graph_loader
        self.destination_path_resolver = destination_path_resolver
        self.project_registration = project_registration
        self.approval_verifier = approval_verifier
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        if not callable(self.clock):
            raise ValueError("clock must be callable")

    @staticmethod
    def _actor_id(actor: AuthenticatedHostActor) -> str:
        return f"{actor.actor_identity.issuer}::{actor.actor_identity.subject}"

    @staticmethod
    def _transition_name(source: AssetStatus, target: AssetStatus) -> str:
        names = {
            (AssetStatus.ACTIVE, AssetStatus.TRASH): "active_to_trash",
            (AssetStatus.TRASH, AssetStatus.ACTIVE): "trash_to_active",
            (AssetStatus.ACTIVE, AssetStatus.PERMANENTLY_DELETED): "active_to_permanently_deleted",
            (AssetStatus.TRASH, AssetStatus.PERMANENTLY_DELETED): "trash_to_permanently_deleted",
        }
        try:
            return names[(source, target)]
        except KeyError as exc:
            raise InvalidAssetTransitionError(
                f"transition from {source.value} to {target.value} is not permitted"
            ) from exc

    @staticmethod
    def _unknown_object(
        role: str, provider_id: str, source_path: str | None,
        destination_path: str | None, size: int | None, digest: str | None,
        at: datetime,
    ) -> LifecycleObjectEvidence:
        if source_path is None:
            return LifecycleObjectEvidence(
                role=role, result="intentionally_absent", provider_id=None,
                object_path=None, source_path=None, destination_path=None,
                byte_length=None, sha256=None, verification_method="not_applicable",
                verified_at=at, provider_response_reference="not-applicable",
            )
        path = source_path if destination_path is None else destination_path
        return LifecycleObjectEvidence(
            role=role, result="unknown", provider_id=provider_id, object_path=path,
            source_path=source_path, destination_path=destination_path,
            byte_length=size, sha256=digest, verification_method="pending",
            verified_at=at, provider_response_reference="pending",
        )

    def _persist_envelope(
        self, stored: StoredOperationEnvelope, updated: OperationEnvelope, *, message: str
    ) -> StoredOperationEnvelope:
        try:
            return self.envelope_store.update(
                updated, expected_sha=stored.blob_sha, message=message
            )
        except RegistrationConflictError as exc:
            try:
                latest = self.envelope_store.load(updated.operation_id)
            except Exception as inspect_error:
                raise LifecycleOperationReconciliationRequiredError(
                    "operation checkpoint conflict and read-back are uncertain"
                ) from inspect_error
            if latest is not None and latest.envelope.to_json() == updated.to_json():
                return latest
            raise LifecycleOperationReconciliationRequiredError(
                "operation envelope changed concurrently; inspect its latest checkpoint"
            ) from exc
        except RegistrationRemoteError as exc:
            try:
                latest = self.envelope_store.load(updated.operation_id)
            except Exception as inspect_error:
                raise LifecycleOperationReconciliationRequiredError(
                    "operation checkpoint write outcome and read-back are uncertain"
                ) from inspect_error
            if latest is not None and latest.envelope.to_json() == updated.to_json():
                return latest
            raise LifecycleOperationReconciliationRequiredError(
                "operation checkpoint write outcome is uncertain"
            ) from exc

    def _checkpoint(
        self, stored: StoredOperationEnvelope, target: OperationStatus,
        *, at: datetime, reference: str,
    ) -> StoredOperationEnvelope:
        updated = stored.envelope.advance(target, at=at, evidence_reference=reference)
        return self._persist_envelope(stored, updated, message=f"Lifecycle checkpoint: {target.value}")

    def execute(
        self,
        *,
        asset_id: str,
        target: AssetStatus,
        operation_id: str,
        expected_asset_revision: int,
        reason: str,
        actor: AuthenticatedHostActor,
        at: datetime,
        creator_approval: CreatorApproval | None = None,
    ) -> LifecycleOperationResult:
        if not isinstance(actor, AuthenticatedHostActor):
            raise HostActorAuthenticationError("authenticated trusted-host actor context is required")
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("at must be timezone-aware")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
            raise ValueError("reason must be non-empty and at most 1024 characters")
        if isinstance(expected_asset_revision, bool) or not isinstance(expected_asset_revision, int) or expected_asset_revision < 1:
            raise ValueError("expected_asset_revision must be a positive integer")
        actor_id = self._actor_id(actor)
        actor.assert_valid_for(project_id=self.project_id, at=self.clock())

        with self.mutation_queue.hold(self.project_id):
            # Use the trusted host clock, not the caller's operation timestamp, for expiry.
            actor.assert_valid_for(project_id=self.project_id, at=self.clock())
            stored_record = self.record_store.load()
            if stored_record is None:
                raise AssetRecordNotFoundError("asset record does not exist")
            current = stored_record.record
            if current.project_id != self.project_id:
                raise AssetProjectMismatchError("asset record belongs to another project")
            if current.asset_id != asset_id:
                raise AssetRecordNotFoundError("requested Asset ID does not match the loaded record")
            if self.project_registration is not None:
                self._assert_registered_path(
                    "asset original path", current.repository_path, self.project_registration
                )
                if current.preview_path is not None:
                    self._assert_registered_path(
                        "asset preview path", current.preview_path, self.project_registration
                    )
            existing = self.envelope_store.load(operation_id)
            if existing is not None:
                evidence = existing.envelope.lifecycle_evidence
                if evidence is None or evidence.asset_id != asset_id:
                    raise LifecycleOperationConflictError("operation ID is bound to another request")
                if self.project_registration is not None:
                    for item in evidence.objects:
                        if item.source_path is not None:
                            self._assert_registered_path(
                                f"{item.role} source path", item.source_path, self.project_registration
                            )
                        if item.destination_path is not None:
                            self._assert_registered_path(
                                f"{item.role} destination path", item.destination_path, self.project_registration
                            )
                if evidence.expected_asset_revision != expected_asset_revision or evidence.reason != reason:
                    raise LifecycleOperationConflictError("operation ID was reused with different immutable intent")
                if evidence.to_status != target.value or existing.envelope.actor_id != actor_id:
                    raise LifecycleOperationConflictError("operation ID was reused by a different actor or transition")
                replay_fingerprint = calculate_lifecycle_request_fingerprint(
                    project_id=self.project_id, operation_id=operation_id,
                    asset_id=asset_id, transition=evidence.transition,
                    expected_asset_revision=expected_asset_revision,
                    reason=reason, approval=creator_approval,
                )
                if replay_fingerprint != evidence.request_fingerprint:
                    raise LifecycleOperationConflictError("operation ID was replayed with different approval or request payload")
                fingerprint = evidence.request_fingerprint
                if existing.envelope.status is OperationStatus.RECONCILIATION_REQUIRED:
                    raise LifecycleOperationReconciliationRequiredError(
                        "operation is flagged for reconciliation; automatic replay is blocked"
                    )
                stored_envelope = existing
            else:
                if current.asset_id != asset_id:
                    raise AssetRecordNotFoundError("requested Asset ID does not match the loaded record")
                if current.revision != expected_asset_revision:
                    raise LifecycleOperationConflictError("asset record revision does not match the request")
                transition = self._transition_name(current.status, target)
                verified_approval = None
                if target is AssetStatus.PERMANENTLY_DELETED:
                    if self.project_registration is None or self.approval_verifier is None:
                        raise InvalidAssetTransitionError(
                            "permanent deletion requires trusted project registration and approval verifier"
                        )
                    try:
                        verified_approval = self.approval_verifier.verify(
                            creator_approval, registration=self.project_registration,
                            asset_id=asset_id, operation_id=operation_id,
                            transition=transition, at=at,
                        )
                    except CreatorApprovalError as exc:
                        raise InvalidAssetTransitionError(str(exc)) from exc
                elif creator_approval is not None:
                    raise InvalidAssetTransitionError("creator approval is only valid for permanent deletion")
                fingerprint = calculate_lifecycle_request_fingerprint(
                    project_id=self.project_id, operation_id=operation_id,
                    asset_id=asset_id, transition=transition,
                    expected_asset_revision=expected_asset_revision,
                    reason=reason, approval=creator_approval,
                )
                provider_id = self.object_executor.backend.provider_id
                source_original = current.repository_path
                source_preview = current.preview_path
                destination_original = (
                    self.destination_path_resolver(current, target, "original")
                    if target is not AssetStatus.PERMANENTLY_DELETED else None
                )
                destination_preview = (
                    self.destination_path_resolver(current, target, "preview")
                    if target is not AssetStatus.PERMANENTLY_DELETED and source_preview is not None else None
                )
                if self.project_registration is not None:
                    if destination_original is not None:
                        self._assert_registered_path(
                            "original destination path", destination_original, self.project_registration
                        )
                    if destination_preview is not None:
                        self._assert_registered_path(
                            "preview destination path", destination_preview, self.project_registration
                        )
                objects = (
                    self._unknown_object("original", provider_id, source_original, destination_original,
                                         current.size_bytes, current.sha256, at),
                    self._unknown_object("preview", provider_id, source_preview, destination_preview,
                                         current.preview_size_bytes, current.preview_sha256, at),
                )
                evidence = LifecycleOperationEvidence(
                    project_id=self.project_id, operation_id=operation_id, asset_id=asset_id,
                    transition=transition, from_status=current.status.value, to_status=target.value,
                    expected_asset_revision=expected_asset_revision,
                    request_fingerprint=fingerprint, reason=reason, approval=creator_approval,
                    objects=objects,
                )
                envelope = OperationEnvelope(
                    operation_id=operation_id, project_id=self.project_id,
                    operation_type="lifecycle", actor_id=actor_id,
                    created_at=at, updated_at=at,
                    status=OperationStatus.PREPARED, revision=1,
                    evidence_references=(f"{operation_id}:prepared",),
                    lifecycle_evidence=evidence,
                )
                try:
                    stored_envelope = self.envelope_store.create(
                        envelope, message="Prepare lifecycle operation"
                    )
                except RegistrationConflictError as exc:
                    try:
                        raced = self.envelope_store.load(operation_id)
                    except Exception as inspect_error:
                        raise LifecycleOperationReconciliationRequiredError(
                            "prepared envelope conflict and read-back are uncertain"
                        ) from inspect_error
                    if raced is None:
                        raise LifecycleOperationReconciliationRequiredError(
                            "prepared envelope conflict could not be confirmed by read-back"
                        ) from exc
                    if raced.envelope.lifecycle_evidence is None or (
                        raced.envelope.lifecycle_evidence.request_fingerprint != fingerprint
                        or raced.envelope.actor_id != actor_id
                    ):
                        raise LifecycleOperationConflictError(
                            "operation ID already exists with different immutable intent"
                        ) from exc
                    stored_envelope = raced
                except RegistrationRemoteError as exc:
                    try:
                        raced = self.envelope_store.load(operation_id)
                    except Exception as inspect_error:
                        raise LifecycleOperationReconciliationRequiredError(
                            "prepared envelope create outcome and read-back are uncertain"
                        ) from inspect_error
                    if raced is None:
                        raise LifecycleOperationReconciliationRequiredError(
                            "prepared envelope create outcome is uncertain"
                        ) from exc
                    if (
                        raced.envelope.to_json() != envelope.to_json()
                        or raced.envelope.actor_id != actor_id
                    ):
                        raise LifecycleOperationConflictError(
                            "operation ID already exists with different immutable intent"
                        ) from exc
                    stored_envelope = raced

            envelope = stored_envelope.envelope
            evidence = envelope.lifecycle_evidence
            assert evidence is not None
            if envelope.status in {OperationStatus.PREPARED, OperationStatus.REMOTE_STARTED} and (
                current.revision != evidence.expected_asset_revision
                or current.status.value != evidence.from_status
            ):
                raise LifecycleOperationReconciliationRequiredError(
                    "asset record changed before remote execution; no further binary side effects are permitted"
                )
            if envelope.status is OperationStatus.AUDIT_COMMITTED:
                latest = self.record_store.load()
                if latest is None:
                    raise AssetRecordNotFoundError("completed operation's asset record is missing")
                return LifecycleOperationResult(
                    operation_id, asset_id, envelope.status, latest.record, True
                )

            if envelope.status is OperationStatus.PREPARED:
                # Validate dependency safety before any irreversible provider operation.
                # In particular, permanent deletion must not remove binaries before
                # discovering an active/trash dependent in the project graph.
                dependency_graph = DependencyGraph(tuple(self.dependency_graph_loader()))
                dependency_graph.assert_transition_allowed(asset_id, expected_record=current)
                stored_envelope = self._checkpoint(
                    stored_envelope, OperationStatus.REMOTE_STARTED,
                    at=at, reference=f"{operation_id}:remote-started",
                )
                envelope = stored_envelope.envelope
                evidence = envelope.lifecycle_evidence
                assert evidence is not None

            if envelope.status is OperationStatus.REMOTE_STARTED:
                object_results: dict[str, LifecycleObjectEvidence] = {}
                absence_proofs: list[BinaryObjectAbsenceEvidence] = []
                try:
                    for role, object_intent, size, digest in (
                        ("original", evidence.objects[0], current.size_bytes, current.sha256),
                        ("preview", evidence.objects[1], current.preview_size_bytes, current.preview_sha256),
                    ):
                        source_path = object_intent.source_path
                        destination_path = object_intent.destination_path
                        if source_path is None:
                            object_results[role] = self._unknown_object(
                                role, self.object_executor.backend.provider_id, None, None, None, None, at
                            )
                            continue
                        if target is AssetStatus.PERMANENTLY_DELETED:
                            object_evidence, absence = self.object_executor.delete(
                                role=role, path=source_path, expected_size=size,
                                expected_sha256=digest, operation_id=operation_id, at=at,
                            )
                            object_results[role] = object_evidence
                            absence_proofs.append(absence)
                        else:
                            object_results[role] = self.object_executor.move(
                                role=role, source_path=source_path, destination_path=destination_path,
                                expected_size=size, expected_sha256=digest,
                                operation_id=operation_id, at=at,
                            )
                    new_evidence = replace(evidence, objects=(
                        object_results["original"], object_results["preview"]
                    ))
                except Exception as exc:
                    partial = replace(evidence, objects=tuple(
                        object_results.get(role, evidence.objects[index])
                        for index, role in enumerate(("original", "preview"))
                    ))
                    flagged = envelope.with_lifecycle_evidence(
                        partial, at=at, evidence_reference=f"{operation_id}:partial-remote-evidence"
                    ).require_reconciliation(
                        at=at, evidence_reference=f"{operation_id}:remote-uncertain"
                    )
                    self._persist_envelope(
                        stored_envelope, flagged, message="Flag uncertain lifecycle binary outcome"
                    )
                    raise LifecycleOperationReconciliationRequiredError(
                        "binary operation did not reach verified completion; registry was not changed"
                    ) from exc
                evidence_updated = envelope.with_lifecycle_evidence(
                    new_evidence, at=at, evidence_reference=f"{operation_id}:remote-evidence"
                )
                stored_envelope = self._persist_envelope(
                    stored_envelope, evidence_updated, message="Persist verified lifecycle object evidence"
                )
                stored_envelope = self._checkpoint(
                    stored_envelope, OperationStatus.REMOTE_VERIFIED,
                    at=at, reference=f"{operation_id}:remote-verified",
                )
                envelope = stored_envelope.envelope
                evidence = envelope.lifecycle_evidence
                assert evidence is not None

            if envelope.status is OperationStatus.REMOTE_VERIFIED:
                latest = self.record_store.load()
                if latest is None:
                    raise AssetRecordNotFoundError("asset record disappeared before registry commit")
                if latest.record.project_id != self.project_id or latest.record.asset_id != asset_id:
                    raise AssetProjectMismatchError("registry record identity changed during lifecycle operation")
                if latest.record.revision == evidence.expected_asset_revision:
                    graph = DependencyGraph(tuple(self.dependency_graph_loader()))
                    proofs: tuple[BinaryObjectAbsenceEvidence, ...] = ()
                    verified_approval = None
                    if target is AssetStatus.PERMANENTLY_DELETED:
                        verified_approval = self.approval_verifier.verify(
                            evidence.approval, registration=self.project_registration,
                            asset_id=asset_id, operation_id=operation_id,
                            transition=evidence.transition, at=at,
                        )
                        proofs = tuple(
                            BinaryObjectAbsenceEvidence(
                                role=item.role, provider_id=item.provider_id, path=item.source_path,
                                result="absent_verified", verification_method=item.verification_method,
                                verified_at=item.verified_at,
                                provider_response_reference=item.provider_response_reference,
                            )
                            for item in evidence.objects if item.result == "absent_verified"
                        )
                    present = {item.role: item for item in evidence.objects}
                    updated_record = transition_asset_record(
                        latest.record, target, actor_id=actor_id, reason=reason,
                        transition_at=at, evidence_reference=f"{operation_id}:remote-verified",
                        operation_id=operation_id, dependency_graph=graph,
                        verified_repository_path=(
                            present["original"].destination_path
                            if target is not AssetStatus.PERMANENTLY_DELETED else None
                        ),
                        verified_preview_path=(
                            present["preview"].destination_path
                            if target is not AssetStatus.PERMANENTLY_DELETED and latest.record.preview_path else None
                        ),
                        verified_creator_approval=verified_approval,
                        verified_absence_evidence=proofs,
                    )
                    try:
                        self.record_store.update(
                            updated_record, expected_sha=latest.blob_sha,
                            message=f"Lifecycle {target.value}: {asset_id}",
                        )
                        committed_record = updated_record
                    except RegistrationConflictError as exc:
                        flagged = stored_envelope.envelope.require_reconciliation(
                            at=at,
                            evidence_reference=f"{operation_id}:registry-cas-conflict",
                        )
                        self._persist_envelope(
                            stored_envelope, flagged,
                            message="Flag lifecycle registry compare-and-swap conflict",
                        )
                        raise LifecycleOperationReconciliationRequiredError(
                            "registry compare-and-swap conflict after remote verification; "
                            "binary operations will not be repeated"
                        ) from exc
                    except RegistrationRemoteError as exc:
                        # A remote write can commit while its acknowledgement is lost.
                        # Confirm the exact target record before advancing. If the
                        # read-back itself is unavailable or inconclusive, persist a
                        # reconciliation gate so replay cannot blindly repeat the
                        # registry mutation after already-completed binary effects.
                        try:
                            check = self.record_store.load()
                        except Exception as inspect_error:
                            flagged = stored_envelope.envelope.require_reconciliation(
                                at=at,
                                evidence_reference=f"{operation_id}:registry-outcome-unknown",
                            )
                            self._persist_envelope(
                                stored_envelope, flagged,
                                message="Flag uncertain lifecycle registry write outcome",
                            )
                            raise LifecycleOperationReconciliationRequiredError(
                                "registry write outcome and read-back are uncertain after remote verification"
                            ) from inspect_error
                        if check is None or check.record != updated_record:
                            flagged = stored_envelope.envelope.require_reconciliation(
                                at=at,
                                evidence_reference=f"{operation_id}:registry-outcome-unconfirmed",
                            )
                            self._persist_envelope(
                                stored_envelope, flagged,
                                message="Flag unconfirmed lifecycle registry write outcome",
                            )
                            raise LifecycleOperationReconciliationRequiredError(
                                "registry write outcome is uncertain after remote verification"
                            ) from exc
                        committed_record = check.record
                elif (
                    latest.record.operation_id == operation_id
                    and latest.record.status is target
                ):
                    committed_record = latest.record
                else:
                    raise LifecycleOperationReconciliationRequiredError(
                        "registry revision changed after remote verification; manual reconciliation required"
                    )
                stored_envelope = self._checkpoint(
                    stored_envelope, OperationStatus.REGISTRY_COMMITTED,
                    at=at, reference=f"{operation_id}:registry-committed",
                )
                envelope = stored_envelope.envelope
                evidence = envelope.lifecycle_evidence
                assert evidence is not None
            else:
                latest = self.record_store.load()
                if latest is None:
                    raise AssetRecordNotFoundError("asset record is missing")
                committed_record = latest.record

            if envelope.status is OperationStatus.REGISTRY_COMMITTED:
                if committed_record.status is not target or committed_record.operation_id != operation_id:
                    raise LifecycleOperationReconciliationRequiredError(
                        "registry checkpoint does not match the authoritative asset record"
                    )
                previous_record = replace(
                    committed_record, status=AssetStatus(evidence.from_status),
                    revision=evidence.expected_asset_revision,
                )
                receipt = AssetLifecycleReceipt(
                    previous_record=previous_record, current_record=committed_record,
                    actor_id=envelope.actor_id, reason=evidence.reason,
                    transition_at=envelope.updated_at,
                    evidence_reference=f"{operation_id}:remote-verified",
                )
                event_id = "audit-" + hashlib.sha256(operation_id.encode("utf-8")).hexdigest()
                try:
                    record_lifecycle_audit(
                        receipt, event_id=event_id, operation_id=operation_id,
                        store=self.audit_store,
                    )
                except Exception as exc:
                    raise LifecycleOperationReconciliationRequiredError(
                        "registry is committed but audit append is uncertain; do not repeat binary operations"
                    ) from exc
                stored_envelope = self._checkpoint(
                    stored_envelope, OperationStatus.AUDIT_COMMITTED,
                    at=at, reference=f"{operation_id}:audit-committed",
                )
                envelope = stored_envelope.envelope

            latest = self.record_store.load()
            if latest is None:
                raise AssetRecordNotFoundError("asset record is missing after lifecycle completion")
            return LifecycleOperationResult(
                operation_id, asset_id, envelope.status, latest.record,
                envelope.status is OperationStatus.AUDIT_COMMITTED,
            )
