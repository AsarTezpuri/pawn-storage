"""Project-agnostic storage engine core primitives."""

from .github_transport import ContentsTransportError, GitHubContentsHTTPTransport, GitHubTokenProvider
from .repository_inventory import GitHubRepositoryInventoryLoader, RepositoryInventoryError
from .github_token_provider import CallbackGitHubTokenProvider
from .asset_id import AssetId
from .naming import unique_stored_filename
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
from .mutation_queue import ProjectMutationQueue, build_process_local_mutation_guard_factory
from .deployment import SingleWriterDeployment, SingleWriterDeploymentError, validate_single_writer_deployment
from .host_auth_hmac import HMACHostActorProofVerifier, HostAssertionKeyResolver, HostAssertionReplayGuard, sign_host_actor_assertion
from .host_auth_key_provider import CallbackHostAssertionKeyResolver
from .host_auth_issuer import HMACHostActorAssertionIssuer, HostActorAssertionIssuanceError
from .host_auth_security import TrustedHostActorSecurity, build_trusted_host_actor_security
from .github_assertion_replay import GitHubContentsHostAssertionReplayGuard
from .host_auth import (
    AuthenticatedHostActor, HostActorAssertion, HostActorAuthenticationError,
    HostActorProofVerifier, TrustedHostActorAuthenticator,
)
from .dependency_graph import (
    BlockingDependencyError, DependencyCycleError, DependencyGraph,
    DependencyGraphError, MissingBlockingDependencyError,
)
from .lifecycle import (
    AssetCreatorApprovalError, AssetDependencyCheckError, AssetLifecycleConflictError, AssetLifecycleCoordinator, AssetLifecycleReceipt,
    AssetLifecycleReconciliationRequiredError, AssetProjectMismatchError,
    AssetRecordNotFoundError as AssetLifecycleRecordNotFoundError,
    InvalidAssetTransitionError, transition_asset_record,
)
from .lifecycle_audit import record_lifecycle_audit
from .lifecycle_operation import (
    LifecycleOperationConflictError, LifecycleOperationCoordinator,
    LifecycleOperationError, LifecycleOperationReconciliationRequiredError,
    LifecycleOperationResult,
)
from .reconciliation import EvidenceState, ReconciliationDecision, ReconciliationEvidence, assess_reconciliation
from .lifecycle_evidence import (
    BulkManifestBinding, LifecycleObjectEvidence, LifecycleOperationEvidence,
    calculate_lifecycle_request_fingerprint,
)
from .lifecycle_objects import LifecycleObjectExecutionError, LifecycleObjectExecutor
from .operation_envelope import (
    GitHubContentsOperationEnvelopeStore, OperationEnvelope, OperationStatus,
    StoredOperationEnvelope,
)
from .audit import AuditEvent, AuditEventConflictError, AuditEventStoreError, GitHubContentsAuditEventStore, StoredAuditEvent
from .quota import DEFAULT_QUOTA_POLICY, QuotaPolicy
from .production_admission import (
    ProductionAdmissionError, ProductionEstimateRequiredError,
    ProductionOutputEstimate, ProductionPipelineAdmissionService,
    ProductionPipelineAlreadyReservedError, ProductionPipelineCompletion,
    ProductionPipelineReceipt, ProductionPipelineReconciliationRequiredError,
    ProductionQuotaSettlementError,
)
from .creator_approval import (
    ApprovalProofVerifier, CreatorApproval, CreatorApprovalDecision,
    CreatorApprovalError, CreatorApprovalRejectedError, CreatorApprovalVerificationError,
    RegisteredCreatorApprovalVerifier, VerifiedCreatorApproval,
)
from .project import CreatorIdentity, ProjectRegistration, ProjectStatus
from .trusted_host_factory import (
    GitHubTrustedHostProductionPipelineFactory, TrustedHostStorageFactoryError,
)
from .trusted_host import (
    TrustedHostAssetUploadService, TrustedHostLifecycleService,
    TrustedHostProjectContext, TrustedHostProjectResolver,
    TrustedProjectBindingError, TrustedProjectInactiveError,
    TrustedProjectNotRegisteredError, TrustedProjectResolutionError,
    TrustedHostProductionPipelineService,
)
from .upload_orchestration import (
    BinaryUploadReceipt, QuotaAwareBinaryUploadService, UploadReconciliationRequiredError,
)
from .upload_pipeline import (
    AssetUploadCoordinator, AssetUploadError, AssetUploadProjectError,
    AssetUploadReceipt, AssetUploadReconciliationRequiredError,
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
from .retrieval import (
    AssetBinaryMissingError, AssetIntegrityError, AssetRecordNotFoundError,
    AssetRetrievalError, AssetRetrievalReceipt, AssetUnavailableError,
    VerifiedAssetRetrievalService,
)

__all__ = [
    "GitHubContentsHTTPTransport", "GitHubTokenProvider", "CallbackGitHubTokenProvider", "ContentsTransportError",
    "GitHubRepositoryInventoryLoader", "RepositoryInventoryError",
    "QuotaAwareBinaryUploadService", "BinaryUploadReceipt", "UploadReconciliationRequiredError",
    "AssetUploadCoordinator", "AssetUploadError", "AssetUploadProjectError",
    "AssetUploadReceipt", "AssetUploadReconciliationRequiredError",
    "GitHubContentsBinaryObjectStore", "BinaryObjectEvidence",
    "BinaryObjectAlreadyExistsError", "BinaryObjectConflictError",
    "BinaryObjectIntegrityError", "BinaryObjectNotFoundError",
    "BinaryObjectPermissionError", "BinaryObjectRateLimitError", "BinaryObjectRemoteError", "BinaryObjectStillPresentError",
    "AssetId", "unique_stored_filename", "AssetIdAllocationConflictError", "AssetIdAllocationError", "AssetIdAllocator",
    "AssetIdCounterScope", "AssetIdCounterState", "AssetIdReservation",
    "GitHubContentsAssetIdCounterStore", "StoredAssetIdCounterState", "counter_state_path",
    "QuotaReservation", "QuotaReservationLedger", "QuotaReservationStatus",
    "ProductionAdmissionError", "ProductionEstimateRequiredError",
    "ProductionOutputEstimate", "ProductionPipelineAdmissionService",
    "ProductionPipelineAlreadyReservedError", "ProductionPipelineCompletion",
    "ProductionPipelineReceipt", "ProductionPipelineReconciliationRequiredError",
    "ProductionQuotaSettlementError",
    "GitHubContentsQuotaReservationStore", "StoredQuotaReservationLedger",
    "MeasuredUsageSnapshot", "MissingUsageSnapshotError", "QuotaAdmissionConflictError",
    "QuotaAdmissionResult", "QuotaAdmissionService", "QuotaExceededError",
    "QuotaOperationAlreadyResolvedError", "StaleUsageSnapshotError", "ProjectMutationQueue", "build_process_local_mutation_guard_factory",
    "SingleWriterDeployment", "SingleWriterDeploymentError", "validate_single_writer_deployment",
    "HostActorAssertion", "AuthenticatedHostActor", "HostActorAuthenticationError",
    "HostActorProofVerifier", "TrustedHostActorAuthenticator",
    "HMACHostActorProofVerifier", "HostAssertionKeyResolver", "HostAssertionReplayGuard", "sign_host_actor_assertion",
    "CallbackHostAssertionKeyResolver", "HMACHostActorAssertionIssuer", "HostActorAssertionIssuanceError",
    "TrustedHostActorSecurity", "build_trusted_host_actor_security",
    "GitHubContentsHostAssertionReplayGuard",
    "AssetCreatorApprovalError", "AssetDependencyCheckError", "AssetLifecycleConflictError", "AssetLifecycleCoordinator", "AssetLifecycleReceipt",
    "AssetLifecycleReconciliationRequiredError", "AssetProjectMismatchError",
    "AssetLifecycleRecordNotFoundError", "InvalidAssetTransitionError", "transition_asset_record",
    "OperationEnvelope", "OperationStatus", "StoredOperationEnvelope",
    "EvidenceState", "ReconciliationEvidence", "ReconciliationDecision", "assess_reconciliation",
    "GitHubContentsOperationEnvelopeStore", "calculate_lifecycle_request_fingerprint",
    "record_lifecycle_audit", "LifecycleOperationCoordinator", "LifecycleOperationResult",
    "LifecycleOperationError", "LifecycleOperationConflictError",
    "LifecycleOperationReconciliationRequiredError", "AuditEvent", "AuditEventConflictError", "AuditEventStoreError",
    "GitHubContentsAuditEventStore", "StoredAuditEvent",
    "AssetRecord", "AssetScope", "AssetStatus", "DEFAULT_QUOTA_POLICY",
    "VerifiedAssetRetrievalService", "AssetRetrievalReceipt", "AssetRetrievalError",
    "AssetRecordNotFoundError", "AssetUnavailableError", "AssetBinaryMissingError",
    "AssetIntegrityError",
    "DependencyReference", "DuplicateMetadata", "DependencyGraph", "DependencyGraphError",
    "MissingBlockingDependencyError", "BlockingDependencyError", "DependencyCycleError",
    "CreatorIdentity", "ProjectRegistration", "ProjectStatus",
    "TrustedHostAssetUploadService", "TrustedHostLifecycleService",
    "TrustedHostProjectContext", "TrustedHostProjectResolver",
    "TrustedProjectResolutionError", "TrustedProjectNotRegisteredError",
    "TrustedProjectBindingError", "TrustedProjectInactiveError",
    "TrustedHostProductionPipelineService",
    "GitHubTrustedHostProductionPipelineFactory", "TrustedHostStorageFactoryError",
    "CreatorApproval", "CreatorApprovalDecision", "CreatorApprovalError",
    "CreatorApprovalRejectedError", "CreatorApprovalVerificationError",
    "VerifiedCreatorApproval", "ApprovalProofVerifier", "RegisteredCreatorApprovalVerifier",
    "GitHubContentsRegistrationStore", "GitHubContentsAssetRecordStore",
    "StoredAssetRecord", "StoredProjectRegistration", "QuotaPolicy",
]

from .host_auth_github_replay import GitHubContentsAssertionReplayGuard

from .host_identity import CallbackHostSessionValidator, HostSessionIdentity, HostSessionValidationError, HostSessionValidator
from .host_auth_boundary import TrustedHostActorAssertionBoundary
from .host_auth_github_factory import build_github_trusted_host_actor_boundary
