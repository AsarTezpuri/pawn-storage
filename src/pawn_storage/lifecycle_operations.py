"""Ordered, CAS-backed orchestration for one asset lifecycle operation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
import hashlib
import json
from typing import Callable, Iterable, Protocol

from .audit import StoredAuditEvent
from .binary_store import BinaryObjectAbsenceEvidence
from .creator_approval import (
    CreatorApproval, CreatorApprovalError, RegisteredCreatorApprovalVerifier,
    VerifiedCreatorApproval,
)
from .dependency_graph import DependencyGraph
from .lifecycle import AssetLifecycleReceipt, InvalidAssetTransitionError, transition_asset_record
from .lifecycle_audit import AuditEventAppender, record_lifecycle_audit
from .lifecycle_evidence import LifecycleObjectEvidence, LifecycleOperationEvidence
from .lifecycle_objects import LifecycleObjectExecutionError, LifecycleObjectExecutor
from .mutation_queue import ProjectMutationQueue
from .operation_envelope import (
    OperationEnvelope, OperationStatus, StoredOperationEnvelope,
)
from .project import ProjectRegistration
from .registry import AssetRecord, AssetStatus
from .persistence import RegistrationConflictError


class LifecycleOperationError(RuntimeError):
    """Base error for lifecycle operation orchestration."""


class LifecycleOperationConflictError(LifecycleOperationError):
    """The request or a compare-and-swap revision conflicts with existing state."""


class LifecycleOperationAuthorizationError(LifecycleOperationError):
    """Dependency or creator-approval policy rejected the operation."""


class LifecycleOperationReconciliationRequiredError(LifecycleOperationError):
    """A remote or persisted checkpoint is uncertain and must be reconciled."""


class AssetRecordStore(Protocol):
    def load(self): ...
    def update(self, record: AssetRecord, *, expected_sha: str, message: str) -> str: ...


class OperationEnvelopeStore(Protocol):
    def load(self, operation_id: str) -> StoredOperationEnvelope | None: ...
    def create(self, envelope: OperationEnvelope, *, message: str) -> StoredOperationEnvelope: ...
    def update(self, envelope: OperationEnvelope, *, expected_sha: str, message: str) -> StoredOperationEnvelope: ...


class LifecyclePathPolicy(Protocol):
    def trash_path(self, active_path: str) -> str: ...


@dataclass(frozen=True, slots=True)
class PrefixTrashPathPolicy:
    prefix: str = "trash"

    def __post_init__(self) -> None:
        if (
            not isinstance(self.prefix, str) or not self.prefix
            or self.prefix.startswith("/") or "\\" in self.prefix
            or any(part in {"", ".", ".."} for part in self.prefix.split("/"))
        ):
            raise ValueError("trash prefix must be a safe repository-relative path")

    def trash_path(self, active_path: str) -> str:
        if not isinstance(active_path, str) or not active_path or active_path.startswith(self.prefix + "/"):
            raise ValueError("active path is invalid or already in Trash")
        return f"{self.prefix}/{active_path}"


@dataclass(frozen=True, slots=True)
class _ObjectSpec:
    role: str
    source_path: str
    destination_path: str | None
    expected_size: int
    expected_sha256: str


@dataclass(frozen=True, slots=True)
class LifecycleOperationReceipt:
    operation: OperationEnvelope
    record: AssetRecord
    audit_event: StoredAuditEvent | None
    already_completed: bool = False


class LifecycleOperationCoordinator:
    """Persist prepared → remote_started → remote_verified → registry_committed → audit_committed.

    The supplied record-store factory must resolve the authoritative record for
    an Asset ID. The dependency loader must return a complete, consistent
    project snapshot. A shared ProjectMutationQueue serializes this sequence
    within the trusted single-writer host; GitHub blob-SHA compare-and-swap
    remains the persistence conflict guard.
    """

    def __init__(
        self,
        *,
        project_registration: ProjectRegistration,
        record_store_factory: Callable[[str], AssetRecordStore],
        operation_store: OperationEnvelopeStore,
        audit_store: AuditEventAppender,
        binary_backend,
        dependency_graph_loader: Callable[[], Iterable[AssetRecord]],
        mutation_queue: ProjectMutationQueue,
        approval_verifier: RegisteredCreatorApprovalVerifier | None = None,
        path_policy: LifecyclePathPolicy | None = None,
    ) -> None:
        if not isinstance(project_registration, ProjectRegistration):
            raise ValueError("project_registration must be a ProjectRegistration")
        if not callable(record_store_factory):
            raise ValueError("record_store_factory must resolve AssetRecord stores")
        for name, obj, method in (
            ("operation_store", operation_store, "load"),
            ("audit_store", audit_store, "append"),
            ("dependency_graph_loader", dependency_graph_loader, None),
        ):
            if obj is None or (method and not callable(getattr(obj, method, None))):
                raise ValueError(f"{name} is missing its required interface")
        if not callable(getattr(operation_store, "create", None)) or not callable(getattr(operation_store, "update", None)):
            raise ValueError("operation_store must provide create and compare-and-swap update")
        if not callable(dependency_graph_loader):
            raise ValueError("dependency_graph_loader must be callable")
        if not isinstance(mutation_queue, ProjectMutationQueue):
            raise ValueError("mutation_queue must be a ProjectMutationQueue")
        if approval_verifier is not None and not isinstance(approval_verifier, RegisteredCreatorApprovalVerifier):
            raise ValueError("approval_verifier must be a RegisteredCreatorApprovalVerifier")
        self.registration = project_registration
        self.project_id = project_registration.project_id
        self.record_store_factory = record_store_factory
        self.operation_store = operation_store
        self.audit_store = audit_store
        self.executor = LifecycleObjectExecutor(binary_backend)
        self.dependency_graph_loader = dependency_graph_loader
        self.mutation_queue = mutation_queue
        self.approval_verifier = approval_verifier
        self.path_policy = path_policy or PrefixTrashPathPolicy()

    def execute(
        self,
        *,
        asset_id: str,
        target: AssetStatus,
        operation_id: str,
        actor_id: str,
        reason: str,
        at: datetime,
        creator_approval: CreatorApproval | None = None,
        expected_asset_revision: int | None = None,
    ) -> LifecycleOperationReceipt:
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("at must be timezone-aware")
        if not isinstance(target, AssetStatus):
            raise ValueError("target must be an AssetStatus")
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise ValueError("actor_id must be non-empty")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be non-empty")
        with self.mutation_queue.hold(self.project_id):
            return self._execute_locked(
                asset_id=asset_id, target=target, operation_id=operation_id,
                actor_id=actor_id, reason=reason, at=at,
                creator_approval=creator_approval,
                expected_asset_revision=expected_asset_revision,
            )

    def _execute_locked(
        self, *, asset_id: str, target: AssetStatus, operation_id: str,
        actor_id: str, reason: str, at: datetime,
        creator_approval: CreatorApproval | None,
        expected_asset_revision: int | None,
    ) -> LifecycleOperationReceipt:
        record_store = self.record_store_factory(asset_id)
        stored_record = record_store.load()
        if stored_record is None:
            raise LifecycleOperationConflictError("authoritative asset record does not exist")
        record = stored_record.record
        if record.asset_id != asset_id or record.project_id != self.project_id:
            raise LifecycleOperationConflictError("record store returned a different asset or project")
        if creator_approval is not None and not isinstance(creator_approval, CreatorApproval):
            raise LifecycleOperationAuthorizationError("creator_approval must be a structured CreatorApproval")

        existing = self.operation_store.load(operation_id)
        if existing is not None and existing.envelope.lifecycle_evidence is not None:
            stored_approval = existing.envelope.lifecycle_evidence.approval
            if creator_approval is not None and stored_approval is not None and creator_approval != stored_approval:
                raise LifecycleOperationConflictError("operation ID is already bound to different creator approval evidence")
            if creator_approval is None:
                creator_approval = stored_approval
        if record.status is target and record.operation_id == operation_id:
            if existing is None or existing.envelope.lifecycle_evidence is None:
                raise LifecycleOperationReconciliationRequiredError(
                    "asset record names this operation but its durable operation envelope is missing"
                )
            envelope = existing.envelope
            evidence = envelope.lifecycle_evidence
            if envelope.actor_id != actor_id or evidence.reason != reason or evidence.asset_id != asset_id:
                raise LifecycleOperationConflictError("replayed request does not match the committed operation context")
            if expected_asset_revision is not None and expected_asset_revision != evidence.expected_asset_revision:
                raise LifecycleOperationConflictError("replayed request uses a different expected asset revision")
            if creator_approval is not None and creator_approval != evidence.approval:
                raise LifecycleOperationConflictError("replayed request uses different creator approval evidence")
            effective_approval = creator_approval or evidence.approval
            specs, preview_absent = self._specs_from_evidence(evidence)
            fingerprint = self._request_fingerprint(
                asset_id=asset_id, transition=evidence.transition,
                expected_revision=evidence.expected_asset_revision,
                actor_id=actor_id, reason=reason, creator_approval=effective_approval,
                specs=specs, preview_absent=preview_absent,
            )
            if fingerprint != evidence.request_fingerprint:
                raise LifecycleOperationConflictError("replayed request fingerprint does not match committed operation")
            if envelope.status is OperationStatus.AUDIT_COMMITTED:
                return LifecycleOperationReceipt(envelope, record, None, True)
            if envelope.status is OperationStatus.RECONCILIATION_REQUIRED:
                raise LifecycleOperationReconciliationRequiredError("operation is already marked reconciliation_required")
            if envelope.status is OperationStatus.REMOTE_STARTED:
                flagged = envelope.require_reconciliation(
                    at=at, evidence_reference=f"replay-requires-reconciliation:{operation_id}"
                )
                self._save_operation(existing, flagged)
                raise LifecycleOperationReconciliationRequiredError(
                    "remote_started operation cannot be replayed blindly; inspect and reconcile remote state"
                )
            if envelope.status is OperationStatus.PREPARED:
                raise LifecycleOperationReconciliationRequiredError(
                    "asset record committed while operation envelope is still prepared"
                )
            return self._finish_audit_after_registry_commit(
                stored_operation=existing, record=record, target=target,
                actor_id=actor_id, reason=reason, at=at,
            )

        if expected_asset_revision is not None and expected_asset_revision != record.revision:
            raise LifecycleOperationConflictError("expected asset revision is stale")
        transition = self._transition_name(record.status, target)
        specs, preview_absent = self._build_specs(record, transition)
        expected_revision = record.revision
        if transition == "trash_to_permanently_deleted":
            if creator_approval is None or creator_approval.decision.value != "approved":
                raise LifecycleOperationAuthorizationError(
                    "permanent deletion requires an approved creator approval bound to this operation"
                )
            if self.approval_verifier is None:
                raise LifecycleOperationAuthorizationError("registered creator approval verifier is required")
            if (
                creator_approval.project_id != self.project_id
                or creator_approval.asset_id != asset_id
                or creator_approval.operation_id != operation_id
                or creator_approval.transition != transition
            ):
                raise LifecycleOperationAuthorizationError(
                    "creator approval must be bound to the exact project, asset, operation, and transition"
                )
        elif creator_approval is not None:
            raise LifecycleOperationAuthorizationError("creator approval is not valid for this transition")

        fingerprint = self._request_fingerprint(
            asset_id=asset_id, transition=transition, expected_revision=expected_revision,
            actor_id=actor_id, reason=reason, creator_approval=creator_approval,
            specs=specs, preview_absent=preview_absent,
        )
        if existing is None:
            initial_objects = tuple(self._pending_object(spec, at, operation_id) for spec in specs)
            if preview_absent:
                initial_objects += (self._intentionally_absent_preview(at),)
            initial_evidence = LifecycleOperationEvidence(
                project_id=self.project_id, operation_id=operation_id, asset_id=asset_id,
                transition=transition, from_status=record.status.value, to_status=target.value,
                expected_asset_revision=expected_revision, request_fingerprint=fingerprint,
                reason=reason, approval=creator_approval,
                objects=tuple(sorted(initial_objects, key=lambda item: item.role)),
            )
            envelope = OperationEnvelope(
                operation_id=operation_id, project_id=self.project_id,
                operation_type="lifecycle", actor_id=actor_id,
                created_at=at, updated_at=at,
                evidence_references=(f"request:{fingerprint}",),
                lifecycle_evidence=initial_evidence,
            )
            try:
                stored_operation = self.operation_store.create(
                    envelope, message=f"Prepare lifecycle operation {operation_id}"
                )
            except Exception:
                stored_operation = self.operation_store.load(operation_id)
                if stored_operation is None:
                    raise
        else:
            stored_operation = existing

        envelope = stored_operation.envelope
        evidence = envelope.lifecycle_evidence
        if (
            envelope.project_id != self.project_id or envelope.operation_type != "lifecycle"
            or evidence is None or evidence.asset_id != asset_id
            or evidence.request_fingerprint != fingerprint
            or evidence.expected_asset_revision != record.revision
            or evidence.reason != reason or envelope.actor_id != actor_id
        ):
            raise LifecycleOperationConflictError(
                "operation ID already exists with a different request fingerprint, revision, or scope"
            )
        if envelope.status is OperationStatus.AUDIT_COMMITTED:
            raise LifecycleOperationReconciliationRequiredError(
                "audit-committed envelope does not match the current asset record"
            )
        if envelope.status is OperationStatus.REGISTRY_COMMITTED:
            raise LifecycleOperationReconciliationRequiredError(
                "registry-committed envelope does not match the current asset record"
            )
        if envelope.status is OperationStatus.RECONCILIATION_REQUIRED:
            raise LifecycleOperationReconciliationRequiredError(
                "operation is already marked reconciliation_required"
            )
        if envelope.status is OperationStatus.REMOTE_STARTED:
            flagged = envelope.require_reconciliation(
                at=at, evidence_reference=f"replay-requires-reconciliation:{operation_id}"
            )
            self._save_operation(stored_operation, flagged)
            raise LifecycleOperationReconciliationRequiredError(
                "remote_started operation cannot be replayed blindly; inspect and reconcile remote state"
            )

        try:
            verified_approval = self._verify_preconditions(
                record=record, transition=transition, operation_id=operation_id,
                creator_approval=creator_approval, envelope=envelope,
                stored_operation=stored_operation, at=at,
            )
        except Exception as exc:
            if envelope.status is OperationStatus.REMOTE_VERIFIED:
                latest = self.operation_store.load(operation_id) or stored_operation
                flagged = latest.envelope.require_reconciliation(
                    at=at, evidence_reference=f"precommit-reconciliation:{operation_id}"
                )
                self._save_operation(latest, flagged)
                raise LifecycleOperationReconciliationRequiredError(
                    "pre-commit policy changed after remote verification; reconciliation is required"
                ) from exc
            raise
        stored_operation = self.operation_store.load(operation_id) or stored_operation
        envelope = stored_operation.envelope
        evidence = envelope.lifecycle_evidence

        if envelope.status is OperationStatus.PREPARED:
            started = envelope.advance(
                OperationStatus.REMOTE_STARTED, at=at,
                evidence_reference=f"remote-started:{operation_id}",
            )
            stored_operation = self._save_operation(stored_operation, started)
            envelope = stored_operation.envelope
            evidence = envelope.lifecycle_evidence
            objects, absence_proofs, remote_error = self._execute_objects(
                specs=specs, preview_absent=preview_absent, transition=transition,
                operation_id=operation_id, at=at,
            )
            if remote_error is not None:
                partial = replace(evidence, objects=tuple(sorted(objects, key=lambda item: item.role)))
                updated = envelope.with_lifecycle_evidence(
                    partial, at=at, evidence_reference=f"remote-partial:{operation_id}"
                )
                flagged = updated.require_reconciliation(
                    at=at, evidence_reference=f"reconciliation-required:{operation_id}"
                )
                self._save_operation(stored_operation, flagged)
                raise LifecycleOperationReconciliationRequiredError(
                    "original/preview remote operation is partial or uncertain; registry was not changed"
                ) from remote_error
            verified_evidence = replace(evidence, objects=tuple(sorted(objects, key=lambda item: item.role)))
            updated = envelope.with_lifecycle_evidence(
                verified_evidence, at=at, evidence_reference=f"remote-objects-verified:{operation_id}"
            )
            remote_verified = updated.advance(
                OperationStatus.REMOTE_VERIFIED, at=at,
                evidence_reference=f"remote-verified:{operation_id}",
            )
            stored_operation = self._save_operation(stored_operation, remote_verified)
            envelope = stored_operation.envelope
            evidence = envelope.lifecycle_evidence

        if envelope.status is OperationStatus.REMOTE_VERIFIED:
            current_stored = record_store.load()
            if current_stored is None:
                raise LifecycleOperationConflictError("asset record disappeared after remote verification")
            current = current_stored.record
            if current.operation_id == operation_id and current.status is target:
                return self._finish_audit_after_registry_commit(
                    stored_operation=stored_operation, record=current, target=target,
                    actor_id=actor_id, reason=reason, at=at,
                    registry_checkpoint_missing=True,
                )
            if current.status.value != evidence.from_status or current.revision != evidence.expected_asset_revision:
                raise LifecycleOperationConflictError(
                    "asset revision/status changed after remote verification; registry commit refused"
                )
            graph_records = tuple(self.dependency_graph_loader())
            graph = DependencyGraph(graph_records)
            graph.assert_transition_allowed(asset_id, expected_record=current)
            verified_approval = self._verify_approval(
                transition=transition, operation_id=operation_id, asset_id=asset_id,
                creator_approval=evidence.approval, at=at,
            )
            new_record = self._build_updated_record(
                current=current, target=target, transition=transition,
                operation_id=operation_id, actor_id=actor_id, reason=reason,
                at=at, graph=graph, evidence=evidence,
                verified_approval=verified_approval,
            )
            try:
                record_store.update(
                    new_record, expected_sha=current_stored.blob_sha,
                    message=f"Commit lifecycle operation {operation_id}",
                )
            except RegistrationConflictError as exc:
                latest = record_store.load()
                if latest is None or latest.record.operation_id != operation_id or latest.record.status is not target:
                    raise LifecycleOperationConflictError(
                        "asset record compare-and-swap failed after remote verification"
                    ) from exc
                new_record = latest.record
            receipt = AssetLifecycleReceipt(
                current, new_record, actor_id, reason, at,
                f"operation-envelope:{operation_id}", False,
            )
            committed = envelope.advance(
                OperationStatus.REGISTRY_COMMITTED, at=at,
                evidence_reference=f"registry-committed:{operation_id}",
            )
            stored_operation = self._save_operation(stored_operation, committed)
            envelope = stored_operation.envelope

        if envelope.status is OperationStatus.REGISTRY_COMMITTED:
            current_stored = record_store.load()
            if current_stored is None or current_stored.record.operation_id != operation_id or current_stored.record.status is not target:
                raise LifecycleOperationReconciliationRequiredError(
                    "registry_committed envelope does not match the authoritative asset record"
                )
            return self._finish_audit_after_registry_commit(
                stored_operation=stored_operation, record=current_stored.record,
                target=target, actor_id=actor_id, reason=reason, at=at,
            )

        raise LifecycleOperationError(f"unsupported operation checkpoint: {envelope.status.value}")

    def _finish_audit_after_registry_commit(
        self, *, stored_operation: StoredOperationEnvelope, record: AssetRecord,
        target: AssetStatus, actor_id: str, reason: str, at: datetime,
        registry_checkpoint_missing: bool = False,
    ) -> LifecycleOperationReceipt:
        envelope = stored_operation.envelope
        evidence = envelope.lifecycle_evidence
        if evidence is None or record.status is not target or record.operation_id != envelope.operation_id:
            raise LifecycleOperationReconciliationRequiredError(
                "registry state does not match the lifecycle operation envelope"
            )
        if registry_checkpoint_missing:
            committed = envelope.advance(
                OperationStatus.REGISTRY_COMMITTED, at=at,
                evidence_reference=f"registry-committed:{envelope.operation_id}",
            )
            stored_operation = self._save_operation(stored_operation, committed)
            envelope = stored_operation.envelope
        previous = replace(
            record, status=AssetStatus(evidence.from_status),
            revision=evidence.expected_asset_revision,
        )
        receipt = AssetLifecycleReceipt(
            previous, record, actor_id, reason, at,
            f"operation-envelope:{envelope.operation_id}", False,
        )
        event_id = "evt-" + hashlib.sha256(
            f"{self.project_id}:{envelope.operation_id}".encode("utf-8")
        ).hexdigest()[:32]
        audit_event = record_lifecycle_audit(
            receipt, event_id=event_id, operation_id=envelope.operation_id,
            store=self.audit_store,
        )
        audited = envelope.advance(
            OperationStatus.AUDIT_COMMITTED, at=at,
            evidence_reference=f"audit-committed:{event_id}",
        )
        stored_operation = self._save_operation(stored_operation, audited)
        return LifecycleOperationReceipt(stored_operation.envelope, record, audit_event, False)

    def _verify_preconditions(
        self, *, record: AssetRecord, transition: str, operation_id: str,
        creator_approval: CreatorApproval | None,
        envelope: OperationEnvelope, stored_operation: StoredOperationEnvelope,
        at: datetime,
    ) -> VerifiedCreatorApproval | None:
        evidence = envelope.lifecycle_evidence
        if evidence is None:
            raise LifecycleOperationError("lifecycle evidence is missing")
        graph_records = tuple(self.dependency_graph_loader())
        graph = DependencyGraph(graph_records)
        graph.assert_transition_allowed(record.asset_id, expected_record=record)
        graph_digest = hashlib.sha256(json.dumps(
            [item.to_dict() for item in sorted(graph_records, key=lambda item: item.asset_id)],
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        graph_reference = f"dependency-graph:{graph_digest}"
        if graph_reference not in envelope.evidence_references:
            envelope = envelope.with_lifecycle_evidence(
                evidence, at=at, evidence_reference=graph_reference
            )
            stored_operation = self._save_operation(stored_operation, envelope)

        if transition != "trash_to_permanently_deleted":
            if creator_approval is not None:
                raise LifecycleOperationAuthorizationError("creator approval is not valid for this transition")
            return None

        if any(ref.startswith("approval-rejected:") for ref in stored_operation.envelope.evidence_references):
            raise LifecycleOperationAuthorizationError("creator approval was already rejected for this operation ID")
        if self.approval_verifier is None:
            raise LifecycleOperationAuthorizationError("registered creator approval verifier is required")
        try:
            verified = self.approval_verifier.verify(
                creator_approval, registration=self.registration,
                asset_id=record.asset_id, operation_id=operation_id,
                transition=transition, at=at,
            )
        except CreatorApprovalError as exc:
            rejected_ref = "approval-rejected:" + hashlib.sha256(
                repr(creator_approval.to_dict() if creator_approval else None).encode("utf-8")
            ).hexdigest()[:24]
            latest = self.operation_store.load(operation_id) or stored_operation
            if rejected_ref not in latest.envelope.evidence_references:
                updated = latest.envelope.with_lifecycle_evidence(
                    latest.envelope.lifecycle_evidence, at=at,
                    evidence_reference=rejected_ref,
                )
                self._save_operation(latest, updated)
            raise LifecycleOperationAuthorizationError(str(exc)) from exc

        latest = self.operation_store.load(operation_id) or stored_operation
        if not any(ref.startswith("approval-proof:") for ref in latest.envelope.evidence_references):
            reference = "approval-proof:" + hashlib.sha256(
                f"{verified.approval.approval_id}:{verified.verification_reference}".encode("utf-8")
            ).hexdigest()[:24]
            updated_evidence = replace(latest.envelope.lifecycle_evidence, approval=verified.approval)
            updated = latest.envelope.with_lifecycle_evidence(
                updated_evidence, at=at, evidence_reference=reference,
            )
            self._save_operation(latest, updated)
        return verified

    def _build_specs(self, record: AssetRecord, transition: str) -> tuple[list[_ObjectSpec], bool]:
        if transition == "active_to_trash":
            original_destination = self.path_policy.trash_path(record.repository_path)
            specs = [_ObjectSpec("original", record.repository_path, original_destination, record.size_bytes, record.sha256)]
            if record.preview_path is not None:
                specs.append(_ObjectSpec(
                    "preview", record.preview_path, self.path_policy.trash_path(record.preview_path),
                    record.preview_size_bytes, record.preview_sha256,
                ))
            return specs, record.preview_path is None

        if transition == "trash_to_active":
            previous = self.operation_store.load(record.operation_id)
            if previous is None or previous.envelope.lifecycle_evidence is None:
                raise LifecycleOperationConflictError("restore requires the verified prior Active → Trash envelope")
            prior = previous.envelope.lifecycle_evidence
            if prior.transition != "active_to_trash" or prior.asset_id != record.asset_id:
                raise LifecycleOperationConflictError("prior lifecycle envelope is not the matching Trash operation")
            prior_objects = {item.role: item for item in prior.objects}
            original = prior_objects["original"]
            if original.destination_path != record.repository_path or not original.source_path:
                raise LifecycleOperationConflictError("prior envelope does not bind the current trashed original path")
            specs = [_ObjectSpec("original", record.repository_path, original.source_path, record.size_bytes, record.sha256)]
            prior_preview = prior_objects["preview"]
            if record.preview_path is None:
                if prior_preview.result != "intentionally_absent":
                    raise LifecycleOperationConflictError("prior envelope preview state disagrees with current record")
                return specs, True
            if prior_preview.destination_path != record.preview_path or not prior_preview.source_path:
                raise LifecycleOperationConflictError("prior envelope does not bind the current trashed preview path")
            specs.append(_ObjectSpec(
                "preview", record.preview_path, prior_preview.source_path,
                record.preview_size_bytes, record.preview_sha256,
            ))
            return specs, False

        if transition == "trash_to_permanently_deleted":
            specs = [_ObjectSpec("original", record.repository_path, None, record.size_bytes, record.sha256)]
            if record.preview_path is not None:
                specs.append(_ObjectSpec(
                    "preview", record.preview_path, None,
                    record.preview_size_bytes, record.preview_sha256,
                ))
            return specs, record.preview_path is None
        raise LifecycleOperationConflictError("unsupported lifecycle transition")

    def _execute_objects(
        self, *, specs: list[_ObjectSpec], preview_absent: bool,
        transition: str, operation_id: str, at: datetime,
    ) -> tuple[list[LifecycleObjectEvidence], dict[str, BinaryObjectAbsenceEvidence], Exception | None]:
        evidence: dict[str, LifecycleObjectEvidence] = {}
        absence: dict[str, BinaryObjectAbsenceEvidence] = {}
        failure: Exception | None = None
        for spec in specs:
            try:
                if transition == "trash_to_permanently_deleted":
                    item, proof = self.executor.delete(
                        role=spec.role, path=spec.source_path,
                        expected_size=spec.expected_size, expected_sha256=spec.expected_sha256,
                        operation_id=operation_id, at=at,
                    )
                    evidence[spec.role] = item
                    absence[spec.role] = proof
                else:
                    evidence[spec.role] = self.executor.move(
                        role=spec.role, source_path=spec.source_path,
                        destination_path=spec.destination_path,
                        expected_size=spec.expected_size, expected_sha256=spec.expected_sha256,
                        operation_id=operation_id, at=at,
                    )
            except Exception as exc:
                failure = exc
                evidence[spec.role] = self._unknown_object(spec, operation_id, at, exc)
                break
        if failure is not None:
            completed = set(evidence)
            for spec in specs:
                if spec.role not in completed:
                    evidence[spec.role] = self._unknown_object(spec, operation_id, at, failure)
        if preview_absent:
            evidence["preview"] = self._intentionally_absent_preview(at)
        return list(evidence.values()), absence, failure

    def _build_updated_record(
        self, *, current: AssetRecord, target: AssetStatus, transition: str,
        operation_id: str, actor_id: str, reason: str, at: datetime,
        graph: DependencyGraph, evidence: LifecycleOperationEvidence,
        verified_approval: VerifiedCreatorApproval | None,
    ) -> AssetRecord:
        objects = {item.role: item for item in evidence.objects}
        original = objects["original"]
        preview = objects["preview"]
        if transition == "trash_to_permanently_deleted":
            proofs = tuple(
                BinaryObjectAbsenceEvidence(
                    role=item.role, provider_id=item.provider_id, path=item.object_path,
                    result="absent_verified", verification_method=item.verification_method,
                    verified_at=item.verified_at,
                    provider_response_reference=item.provider_response_reference,
                )
                for item in evidence.objects if item.result == "absent_verified"
            )
            return transition_asset_record(
                current, target, actor_id=actor_id, reason=reason,
                transition_at=at, evidence_reference=f"operation-envelope:{operation_id}",
                operation_id=operation_id, dependency_graph=graph,
                verified_creator_approval=verified_approval,
                verified_absence_evidence=proofs,
            )
        if original.result != "present_verified" or not original.destination_path:
            raise LifecycleOperationReconciliationRequiredError("original destination is not verified")
        preview_path = preview.destination_path if preview.result == "present_verified" else None
        return transition_asset_record(
            current, target, actor_id=actor_id, reason=reason,
            transition_at=at, evidence_reference=f"operation-envelope:{operation_id}",
            operation_id=operation_id, dependency_graph=graph,
            verified_repository_path=original.destination_path,
            verified_preview_path=preview_path,
        )

    def _pending_object(self, spec: _ObjectSpec, at: datetime, operation_id: str) -> LifecycleObjectEvidence:
        return LifecycleObjectEvidence(
            role=spec.role, result="unknown", provider_id=self.executor.backend.provider_id,
            object_path=spec.source_path, source_path=spec.source_path,
            destination_path=spec.destination_path, byte_length=spec.expected_size,
            sha256=spec.expected_sha256, verification_method="not_started",
            verified_at=at, provider_response_reference=f"pending:{operation_id}:{spec.role}",
        )

    def _unknown_object(
        self, spec: _ObjectSpec, operation_id: str, at: datetime, error: Exception
    ) -> LifecycleObjectEvidence:
        return LifecycleObjectEvidence(
            role=spec.role, result="unknown", provider_id=self.executor.backend.provider_id,
            object_path=spec.source_path, source_path=spec.source_path,
            destination_path=spec.destination_path, byte_length=spec.expected_size,
            sha256=spec.expected_sha256, verification_method="remote_outcome_uncertain",
            verified_at=at,
            provider_response_reference=f"unknown:{operation_id}:{spec.role}:{type(error).__name__}",
        )

    @staticmethod
    def _intentionally_absent_preview(at: datetime) -> LifecycleObjectEvidence:
        return LifecycleObjectEvidence(
            role="preview", result="intentionally_absent", provider_id=None,
            object_path=None, source_path=None, destination_path=None,
            byte_length=None, sha256=None, verification_method="not_applicable",
            verified_at=at, provider_response_reference="not_applicable",
        )

    def _specs_from_evidence(
        self, evidence: LifecycleOperationEvidence
    ) -> tuple[list[_ObjectSpec], bool]:
        specs = []
        preview_absent = False
        for item in evidence.objects:
            if item.result == "intentionally_absent":
                if item.role != "preview":
                    raise LifecycleOperationConflictError("only preview may be intentionally absent")
                preview_absent = True
                continue
            if (
                not item.source_path or item.byte_length is None or item.sha256 is None
            ):
                raise LifecycleOperationConflictError("persisted lifecycle object evidence lacks request metadata")
            specs.append(_ObjectSpec(
                item.role, item.source_path, item.destination_path,
                item.byte_length, item.sha256,
            ))
        return specs, preview_absent

    def _request_fingerprint(
        self, *, asset_id: str, transition: str, expected_revision: int,
        actor_id: str, reason: str, creator_approval: CreatorApproval | None,
        specs: list[_ObjectSpec], preview_absent: bool,
    ) -> str:
        value = {
            "project_id": self.project_id, "asset_id": asset_id,
            "transition": transition, "expected_asset_revision": expected_revision,
            "actor_id": actor_id, "reason": reason,
            "creator_approval": creator_approval.to_dict() if creator_approval else None,
            "objects": [
                {
                    "role": spec.role, "source_path": spec.source_path,
                    "destination_path": spec.destination_path,
                    "byte_length": spec.expected_size, "sha256": spec.expected_sha256,
                }
                for spec in specs
            ],
            "preview_intentionally_absent": preview_absent,
        }
        return hashlib.sha256(json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()

    @staticmethod
    def _transition_name(source: AssetStatus, target: AssetStatus) -> str:
        transitions = {
            (AssetStatus.ACTIVE, AssetStatus.TRASH): "active_to_trash",
            (AssetStatus.TRASH, AssetStatus.ACTIVE): "trash_to_active",
            (AssetStatus.TRASH, AssetStatus.PERMANENTLY_DELETED): "trash_to_permanently_deleted",
        }
        try:
            return transitions[(source, target)]
        except KeyError as exc:
            raise LifecycleOperationConflictError(
                f"transition {source.value} → {target.value} is not permitted"
            ) from exc

    def _verify_approval(
        self, *, transition: str, operation_id: str, asset_id: str,
        creator_approval: CreatorApproval | None, at: datetime,
    ) -> VerifiedCreatorApproval | None:
        if transition != "trash_to_permanently_deleted":
            return None
        if self.approval_verifier is None:
            raise LifecycleOperationAuthorizationError("registered creator approval verifier is required")
        try:
            return self.approval_verifier.verify(
                creator_approval, registration=self.registration,
                asset_id=asset_id, operation_id=operation_id,
                transition=transition, at=at,
            )
        except CreatorApprovalError as exc:
            raise LifecycleOperationAuthorizationError(str(exc)) from exc

    def _save_operation(
        self, stored: StoredOperationEnvelope, envelope: OperationEnvelope
    ) -> StoredOperationEnvelope:
        try:
            return self.operation_store.update(
                envelope, expected_sha=stored.blob_sha,
                message=f"Update lifecycle operation {envelope.operation_id}",
            )
        except RegistrationConflictError as exc:
            raise LifecycleOperationConflictError(
                "operation envelope compare-and-swap failed; reload and reconcile"
            ) from exc
