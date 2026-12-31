"""End-to-end, quota-reserved asset upload into a registered project repository.

The coordinator is deliberately a single-writer workflow, not a distributed
transaction. It never deletes partially uploaded objects automatically.
"""

from __future__ import annotations

import hashlib
from functools import wraps
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Protocol
from zoneinfo import ZoneInfo

from .allocator import AssetIdAllocator
from .binary_store import (
    BinaryObjectAlreadyExistsError, BinaryObjectEvidence, BinaryObjectRemoteError,
)
from .counters import AssetIdCounterScope
from .project import ProjectRegistration, ProjectStatus
from .quota_admission import MeasuredUsageSnapshot, QuotaAdmissionService
from .quota_reservations import QuotaReservationStatus
from .registry import AssetRecord, AssetScope, AssetStatus, DependencyReference, DuplicateMetadata
from .naming import unique_stored_filename


class AssetUploadError(RuntimeError):
    """Base class for end-to-end asset upload failures."""


class AssetUploadReconciliationRequiredError(AssetUploadError):
    """A remote or durable write is uncertain; do not retry automatically."""


class AssetUploadProjectError(AssetUploadError):
    """The registered project or requested asset catalogue entry is invalid."""


class AssetRecordStore(Protocol):
    path: str

    def load(self) -> object | None: ...
    def create(self, record: AssetRecord, *, message: str) -> str: ...


class BinaryObjectWriter(Protocol):
    def create(self, path: str, content: bytes, *, message: str) -> BinaryObjectEvidence: ...
    def inspect(self, path: str) -> BinaryObjectEvidence: ...


@dataclass(frozen=True, slots=True)
class AssetUploadReceipt:
    record: AssetRecord
    record_blob_sha: str
    original_evidence: BinaryObjectEvidence
    preview_evidence: BinaryObjectEvidence | None
    quota_status: str
    recovered_objects: tuple[str, ...]


def _project_mutation_guarded(method):
    """Hold one project lease across the complete synchronous upload workflow."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.quota_admission.mutation_guard:
            return method(self, *args, **kwargs)
    return wrapped


def _safe_path(value: str, *, name: str) -> str:
    if (
        not isinstance(value, str) or not value or value.startswith("/")
        or "\\" in value or "\x00" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or value.split("/")[0].lower() == ".git"
    ):
        raise ValueError(f"{name} must be a safe repository-relative POSIX path")
    return value


class AssetUploadCoordinator:
    """Allocate, reserve quota, upload/verify binaries, then create the registry record.

    The caller injects a trusted, already-loaded ProjectRegistration and path
    resolvers. The registration must come from the trusted host's authoritative
    registration store, never from an untrusted upload request. Repository
    bindings and required path roots are checked before any binary side effect.
    """

    def __init__(
        self,
        *,
        registration: ProjectRegistration,
        allocator: AssetIdAllocator,
        quota_admission: QuotaAdmissionService,
        binary_store: BinaryObjectWriter,
        record_store_resolver: Callable[[str], AssetRecordStore],
        binary_path_resolver: Callable[[str, str], str],
        clock: Callable[[], datetime],
    ) -> None:
        if not isinstance(registration, ProjectRegistration):
            raise ValueError("registration must be a trusted ProjectRegistration")
        if registration.status is not ProjectStatus.ACTIVE:
            raise AssetUploadProjectError("project registration is not active")
        if not isinstance(allocator, AssetIdAllocator):
            raise ValueError("allocator must be an AssetIdAllocator")
        if not isinstance(quota_admission, QuotaAdmissionService):
            raise ValueError("quota_admission must be a QuotaAdmissionService")
        if quota_admission.store.project_id != registration.project_id:
            raise AssetUploadProjectError("quota ledger belongs to another project")
        self._validate_repository_binding(
            quota_admission.store, registration, "quota ledger store"
        )
        quota_path = getattr(quota_admission.store, "path", None)
        if not isinstance(quota_path, str) or not quota_path.strip():
            raise AssetUploadProjectError(
                "quota ledger store must expose its repository-relative path"
            )
        if not any(
            quota_path == root or quota_path.startswith(root.rstrip("/") + "/")
            for root in registration.required_paths
        ):
            raise AssetUploadProjectError(
                "quota ledger path is outside the project's registered required paths"
            )
        if quota_admission.policy != registration.quota_policy:
            raise AssetUploadProjectError("quota admission policy does not match project registration")
        if binary_store is None or not all(
            callable(getattr(binary_store, name, None)) for name in ("create", "inspect")
        ):
            raise ValueError("binary_store must provide create and inspect")
        self._validate_repository_binding(binary_store, registration, "binary store")
        counter_store = allocator.store
        for name, expected in (
            ("owner", registration.repository_owner),
            ("repository", registration.repository_name),
            ("branch", registration.default_branch),
            ("project_id", registration.project_id),
            ("project_code", registration.project_code),
        ):
            actual = getattr(counter_store, name, None)
            if actual != expected:
                raise AssetUploadProjectError(
                    f"Asset ID counter {name} does not match project registration"
                )
        counter_path_root = getattr(counter_store, "path_root", None)
        if not isinstance(counter_path_root, str) or not counter_path_root.strip():
            raise AssetUploadProjectError(
                "Asset ID counter store must expose its repository-relative path root"
            )
        counter_path_root = _safe_path(
            counter_path_root, name="Asset ID counter path root"
        )
        if not any(
            counter_path_root == root
            or counter_path_root.startswith(root.rstrip("/") + "/")
            for root in registration.required_paths
        ):
            raise AssetUploadProjectError(
                "Asset ID counter path root is outside the project's registered required paths"
            )
        if not callable(record_store_resolver) or not callable(binary_path_resolver):
            raise ValueError("record and binary path resolvers must be callable")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self.registration = registration
        self.allocator = allocator
        self.quota_admission = quota_admission
        self.binary_store = binary_store
        self.record_store_resolver = record_store_resolver
        self.binary_path_resolver = binary_path_resolver
        self.clock = clock

    @_project_mutation_guarded
    def upload(
        self,
        operation_id: str,
        *,
        scope: AssetScope,
        purpose_code: str,
        file_type_code: str,
        original_filename: str,
        stored_filename: str,
        mime_type: str,
        extension: str,
        original_content: bytes,
        snapshot: MeasuredUsageSnapshot,
        message: str,
        preview_content: bytes | None = None,
        original_created_at: datetime | None = None,
        dependencies: tuple[DependencyReference, ...] = (),
    ) -> AssetUploadReceipt:
        self._validate_request(
            operation_id, scope, purpose_code, file_type_code,
            original_filename, stored_filename, mime_type, extension,
            original_content, preview_content, message, dependencies,
        )
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        upload_date = now.astimezone(ZoneInfo(self.registration.timezone)).date()
        total_bytes = len(original_content) + (len(preview_content) if preview_content is not None else 0)

        # Reserve the complete logical asset size once. Separate per-object
        # reservations would undercount the first object against a stale snapshot.
        admission = self.quota_admission.admit_under_guard(
            operation_id, total_bytes, snapshot=snapshot, now=now,
        )
        if admission.already_reserved:
            raise AssetUploadReconciliationRequiredError(
                "operation already has an unresolved quota reservation; reconcile before retry"
            )

        counter_scope = AssetIdCounterScope(
            project_id=self.registration.project_id,
            project_code=self.registration.project_code,
            story_code=scope.story_code,
            purpose_code=purpose_code,
            file_type_code=file_type_code,
            upload_date_local=upload_date,
        )
        try:
            reservation = self.allocator.reserve(
                counter_scope, operation_id=operation_id, reserved_at=now,
            )
            asset_id = reservation.asset_id
            record_store = self.record_store_resolver(asset_id)
            if record_store is None or not all(
                callable(getattr(record_store, name, None)) for name in ("load", "create")
            ):
                raise ValueError("record resolver returned an invalid record store")
            self._validate_repository_binding(record_store, self.registration, "asset record store")
            record_path = getattr(record_store, "path", None)
            if not isinstance(record_path, str) or not record_path.strip():
                raise AssetUploadProjectError(
                    "asset record store must expose its repository-relative path"
                )
            self._validate_registered_path(record_path, "asset record path")
            original_path = _safe_path(
                self.binary_path_resolver(asset_id, "original"), name="original_path"
            )
            preview_path = (
                _safe_path(self.binary_path_resolver(asset_id, "preview"), name="preview_path")
                if preview_content is not None else None
            )
            self._validate_registered_path(original_path, "original binary path")
            if preview_path is not None:
                self._validate_registered_path(preview_path, "preview binary path")
            if preview_path == original_path:
                raise ValueError("original and preview paths must be different")
            if record_path in {original_path, preview_path}:
                raise ValueError("asset record path must differ from binary object paths")

            # Build and validate the complete registry record before any binary
            # side effect. Invalid timestamps/metadata must never strand uploads.
            expected_original_sha = hashlib.sha256(original_content).hexdigest()
            expected_preview_sha = (
                hashlib.sha256(preview_content).hexdigest()
                if preview_content is not None else None
            )
            record = AssetRecord(
                asset_id=asset_id,
                project_id=self.registration.project_id,
                scope=scope,
                purpose_code=purpose_code,
                file_type_code=file_type_code,
                original_filename=original_filename,
                stored_filename=unique_stored_filename(stored_filename, asset_id),
                mime_type=mime_type,
                extension=extension,
                size_bytes=len(original_content),
                sha256=expected_original_sha,
                uploaded_at=now,
                upload_date_local=upload_date,
                repository_path=original_path,
                preview_path=preview_path,
                preview_size_bytes=(len(preview_content) if preview_content is not None else None),
                preview_sha256=expected_preview_sha,
                original_created_at=original_created_at,
                status=AssetStatus.ACTIVE,
                operation_id=operation_id,
                created_at=now,
                updated_at=now,
                duplicate=DuplicateMetadata(),
                dependencies=dependencies,
            )
        except Exception as preflight_error:
            try:
                self._resolve_quota(
                    operation_id, QuotaReservationStatus.RELEASED,
                    f"preflight-failed:no-binary-write:{operation_id}",
                )
            except Exception as settlement_error:
                raise AssetUploadReconciliationRequiredError(
                    "preflight failed before binary writes, but quota release is unconfirmed"
                ) from settlement_error
            raise preflight_error

        recovered: list[str] = []
        try:
            original_evidence, original_recovered = self._create_verified(
                original_path, original_content, message,
            )
            if original_recovered:
                recovered.append("original")
            preview_evidence = None
            if preview_content is not None and preview_path is not None:
                preview_evidence, preview_recovered = self._create_verified(
                    preview_path, preview_content, message,
                )
                if preview_recovered:
                    recovered.append("preview")
        except Exception as exc:
            self._mark_quota_reconciliation(operation_id)
            raise AssetUploadReconciliationRequiredError(
                "one or more binary objects have an uncertain or partial outcome; "
                "quota remains reserved and automatic retry is blocked"
            ) from exc

        try:
            record_sha = record_store.create(record, message=message)
            if not isinstance(record_sha, str) or not record_sha:
                raise ValueError("registry create did not return a valid blob SHA")
        except Exception as write_error:
            # A lost acknowledgement is recoverable only if the exact intended
            # immutable record can be read back. Anything else stays reserved.
            try:
                stored = record_store.load()
            except Exception as read_error:
                self._mark_quota_reconciliation(operation_id)
                raise AssetUploadReconciliationRequiredError(
                    "registry write outcome and read-back are inconclusive; quota remains reserved"
                ) from read_error
            if stored is None or getattr(stored, "record", None) != record:
                self._mark_quota_reconciliation(operation_id)
                raise AssetUploadReconciliationRequiredError(
                    "registry record was not confirmed; uploaded binaries remain reserved for reconciliation"
                ) from write_error
            record_sha = getattr(stored, "blob_sha", None)
            if not isinstance(record_sha, str) or not record_sha:
                self._mark_quota_reconciliation(operation_id)
                raise AssetUploadReconciliationRequiredError(
                    "registry read-back omitted its blob SHA; quota remains reserved"
                ) from write_error

        try:
            self._resolve_quota(
                operation_id, QuotaReservationStatus.COMMITTED,
                f"asset:{asset_id}:original:{original_evidence.sha256}:"
                f"preview:{preview_evidence.sha256 if preview_evidence else 'none'}:"
                f"registry:{record_sha}",
            )
        except Exception as exc:
            raise AssetUploadReconciliationRequiredError(
                "registry record and binaries are verified but quota settlement is unconfirmed"
            ) from exc

        return AssetUploadReceipt(
            record, record_sha, original_evidence, preview_evidence,
            admission.quota_status, tuple(recovered),
        )

    @staticmethod
    def _validate_repository_binding(component, registration, label: str) -> None:
        for name, expected in (
            ("owner", registration.repository_owner),
            ("repository", registration.repository_name),
            ("branch", registration.default_branch),
        ):
            actual = getattr(component, name, None)
            if actual != expected:
                raise AssetUploadProjectError(
                    f"{label} {name} does not match project registration"
                )

    def _validate_registered_path(self, path: str, label: str) -> None:
        safe = _safe_path(path, name=label)
        if not any(
            safe == root or safe.startswith(root.rstrip("/") + "/")
            for root in self.registration.required_paths
        ):
            raise AssetUploadProjectError(
                f"{label} is outside the project's registered required paths"
            )

    def _create_verified(
        self, path: str, content: bytes, message: str,
    ) -> tuple[BinaryObjectEvidence, bool]:
        expected = hashlib.sha256(content).hexdigest()
        try:
            evidence = self.binary_store.create(path, content, message=message)
            recovered = False
        except (BinaryObjectRemoteError, BinaryObjectAlreadyExistsError):
            # Existing paths are never overwritten. A read-back may recover a
            # prior accepted create, but only the exact expected bytes qualify.
            evidence = self.binary_store.inspect(path)
            recovered = True
        if evidence.path != path or evidence.size_bytes != len(content) or evidence.sha256 != expected:
            raise AssetUploadReconciliationRequiredError(
                f"remote object at {path} does not match requested bytes"
            )
        return evidence, recovered

    def _resolve_quota(
        self, operation_id: str, outcome: QuotaReservationStatus, evidence: str,
    ) -> None:
        store = self.quota_admission.store
        stored = store.load()
        if stored is None:
            raise AssetUploadReconciliationRequiredError("quota ledger disappeared")
        updated = stored.ledger.resolve(
            operation_id, outcome=outcome, resolved_at=self.clock(), evidence=evidence,
        )
        if updated != stored.ledger:
            store.update(
                updated, expected_sha=stored.blob_sha,
                message="Resolve end-to-end asset upload quota reservation",
            )

    def _mark_quota_reconciliation(self, operation_id: str) -> None:
        store = self.quota_admission.store
        stored = store.load()
        if stored is None:
            raise AssetUploadReconciliationRequiredError("quota ledger disappeared during reconciliation")
        updated = stored.ledger.mark_reconciliation_required(operation_id)
        if updated != stored.ledger:
            store.update(
                updated, expected_sha=stored.blob_sha,
                message="Flag partial asset upload for reconciliation",
            )

    def _validate_request(
        self, operation_id, scope, purpose_code, file_type_code,
        original_filename, stored_filename, mime_type, extension,
        original_content, preview_content, message, dependencies,
    ) -> None:
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        if "/" in operation_id or "\\" in operation_id:
            raise ValueError("operation_id must not contain path separators")
        if not isinstance(scope, AssetScope):
            raise ValueError("scope must be an AssetScope")
        if purpose_code not in self.registration.allowed_purpose_codes:
            raise AssetUploadProjectError("purpose code is not enabled for this project")
        if file_type_code not in self.registration.allowed_file_type_codes:
            raise AssetUploadProjectError("file type code is not enabled for this project")
        if not isinstance(original_content, bytes) or not original_content:
            raise ValueError("original_content must be non-empty bytes")
        if preview_content is not None and (
            not isinstance(preview_content, bytes) or not preview_content
        ):
            raise ValueError("preview_content must be non-empty bytes when supplied")
        for name, value in (
            ("original_filename", original_filename),
            ("stored_filename", stored_filename),
            ("mime_type", mime_type),
            ("extension", extension),
            ("message", message),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(dependencies, tuple) or any(
            not isinstance(item, DependencyReference) for item in dependencies
        ):
            raise ValueError("dependencies must be a tuple of DependencyReference values")
        if scope.kind == "shared" and scope.story_code != "sh":
            raise ValueError("shared scope must use story code 'sh'")
        if scope.kind == "story" and scope.story_code == "sh":
            raise ValueError("story scope cannot use reserved shared code 'sh'")
