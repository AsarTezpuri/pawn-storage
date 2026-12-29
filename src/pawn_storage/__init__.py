"""Project-agnostic storage engine core primitives."""

from .asset_id import AssetId
from .allocator import AssetIdAllocationConflictError, AssetIdAllocationError, AssetIdAllocator
from .counters import AssetIdCounterScope, AssetIdCounterState, AssetIdReservation
from .counter_persistence import GitHubContentsAssetIdCounterStore, StoredAssetIdCounterState, counter_state_path
from .quota_reservations import QuotaReservation, QuotaReservationLedger, QuotaReservationStatus
from .quota_persistence import GitHubContentsQuotaReservationStore, StoredQuotaReservationLedger
from .quota_admission import (
    MeasuredUsageSnapshot, MissingUsageSnapshotError, QuotaAdmissionConflictError,
    QuotaAdmissionResult, QuotaAdmissionService, QuotaExceededError,
    QuotaOperationAlreadyResolvedError, StaleUsageSnapshotError,
)
from .mutation_queue import ProjectMutationQueue
from .dependency_graph import (
    BlockingDependencyError, DependencyCycleError, DependencyGraph,
    DependencyGraphError, MissingBlockingDependencyError,
)
from .lifecycle import (
    AssetCreatorApprovalError, AssetDependencyCheckError, AssetLifecycleConflictError, AssetLifecycleCoordinator, AssetLifecycleReceipt,
    AssetLifecycleReconciliationRequiredError, AssetProjectMismatchError,
    AssetRecordNotFoundError, InvalidAssetTransitionError, transition_asset_record,
)
from .lifecycle_audit import record_lifecycle_audit
from .reconciliation import EvidenceState, ReconciliationDecision, ReconciliationEvidence, assess_reconciliation
from .lifecycle_evidence import BulkManifestBinding, LifecycleObjectEvidence, LifecycleOperationEvidence
from .lifecycle_objects import LifecycleObjectExecutionError, LifecycleObjectExecutor
from .lifecycle_operations import (
    LifecycleOperationAuthorizationError, LifecycleOperationConflictError,
    LifecycleOperationCoordinator, LifecycleOperationError,
    LifecycleOperationReceipt, LifecycleOperationReconciliationRequiredError,
    PrefixTrashPathPolicy,
)
from .operation_envelope import (
    GitHubContentsOperationEnvelopeStore, OperationEnvelope, OperationStatus,
    StoredOperationEnvelope,
)
from .audit import AuditEvent, AuditEventConflictError, AuditEventStoreError, GitHubContentsAuditEventStore, StoredAuditEvent
from .quota import DEFAULT_QUOTA_POLICY, QuotaPolicy
from .creator_approval import (
    ApprovalProofVerifier, CreatorApproval, CreatorApprovalDecision,
    CreatorApprovalError, CreatorApprovalRejectedError, CreatorApprovalVerificationError,
    RegisteredCreatorApprovalVerifier, VerifiedCreatorApproval,
)
from .project import CreatorIdentity, ProjectRegistration, ProjectStatus
from .upload_orchestration import (
    BinaryUploadReceipt, QuotaAwareBinaryUploadService, UploadReconciliationRequiredError,
)
from .binary_store import (
    BinaryObjectAlreadyExistsError, BinaryObjectConflictError,
    BinaryObjectEvidence, BinaryObjectIntegrityError, BinaryObjectNotFoundError,
    BinaryObjectPermissionError, BinaryObjectRateLimitError, BinaryObjectRemoteError, BinaryObjectStillPresentError,
    GitHubContentsBinaryObjectStore,
)
from .persistence import (
    GitHubContentsAssetRecordStore, GitHubContentsRegistrationStore,
    StoredAssetRecord, StoredProjectRegistration,
)
from .registry import AssetRecord, AssetScope, AssetStatus, DependencyReference, DuplicateMetadata

__all__ = [
    "QuotaAwareBinaryUploadService", "BinaryUploadReceipt", "UploadReconciliationRequiredError",
    "GitHubContentsBinaryObjectStore", "BinaryObjectEvidence",
    "BinaryObjectAlreadyExistsError", "BinaryObjectConflictError",
    "BinaryObjectIntegrityError", "BinaryObjectNotFoundError",
    "BinaryObjectPermissionError", "BinaryObjectRateLimitError", "BinaryObjectRemoteError", "BinaryObjectStillPresentError",
    "AssetId", "AssetIdAllocationConflictError", "AssetIdAllocationError", "AssetIdAllocator",
    "AssetIdCounterScope", "AssetIdCounterState", "AssetIdReservation",
    "GitHubContentsAssetIdCounterStore", "StoredAssetIdCounterState", "counter_state_path",
    "QuotaReservation", "QuotaReservationLedger", "QuotaReservationStatus",
    "GitHubContentsQuotaReservationStore", "StoredQuotaReservationLedger",
    "MeasuredUsageSnapshot", "MissingUsageSnapshotError", "QuotaAdmissionConflictError",
    "QuotaAdmissionResult", "QuotaAdmissionService", "QuotaExceededError",
    "QuotaOperationAlreadyResolvedError", "StaleUsageSnapshotError", "ProjectMutationQueue",
    "AssetCreatorApprovalError", "AssetDependencyCheckError", "AssetLifecycleConflictError", "AssetLifecycleCoordinator", "AssetLifecycleReceipt",
    "AssetLifecycleReconciliationRequiredError", "AssetProjectMismatchError",
    "AssetRecordNotFoundError", "InvalidAssetTransitionError", "transition_asset_record",
    "OperationEnvelope", "OperationStatus", "StoredOperationEnvelope",
    "EvidenceState", "ReconciliationEvidence", "ReconciliationDecision", "assess_reconciliation",
    "GitHubContentsOperationEnvelopeStore",
    "record_lifecycle_audit", "AuditEvent", "AuditEventConflictError", "AuditEventStoreError",
    "GitHubContentsAuditEventStore", "StoredAuditEvent",
    "AssetRecord", "AssetScope", "AssetStatus", "DEFAULT_QUOTA_POLICY",
    "DependencyReference", "DuplicateMetadata", "DependencyGraph", "DependencyGraphError",
    "MissingBlockingDependencyError", "BlockingDependencyError", "DependencyCycleError",
    "CreatorIdentity", "ProjectRegistration", "ProjectStatus",
    "CreatorApproval", "CreatorApprovalDecision", "CreatorApprovalError",
    "CreatorApprovalRejectedError", "CreatorApprovalVerificationError",
    "VerifiedCreatorApproval", "ApprovalProofVerifier", "RegisteredCreatorApprovalVerifier",
    "GitHubContentsRegistrationStore", "GitHubContentsAssetRecordStore",
    "StoredAssetRecord", "StoredProjectRegistration", "QuotaPolicy",
]
