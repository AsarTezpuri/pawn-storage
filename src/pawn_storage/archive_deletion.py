"""Orchestrate verified archive export before creator-approved permanent deletion.

The archive must be read back and verified before the lifecycle coordinator is
called. This service never performs deletion itself; all destructive work remains
inside the authenticated lifecycle coordinator.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from typing import Callable

from .asset_archive import VerifiedAssetArchive, VerifiedAssetArchiveExporter
from .quota_admission import QuotaAdmissionService
from .quota_persistence import QuotaLedgerConflictError, QuotaLedgerRemoteError
from .quota_reservations import QuotaReservationStatus
from .registry import AssetStatus


class ArchiveBeforeDeleteError(RuntimeError):
    """The archive-before-delete request could not be safely prepared."""


@dataclass(frozen=True, slots=True)
class ArchiveDeletionResult:
    archive: VerifiedAssetArchive
    lifecycle_result: object


class ArchiveBeforeDeleteService:
    """Trusted-host coordinator decorator for quota-aware export-before-delete.

    Exact ZIP bytes are reserved before provider creation and committed only
    after exact provider read-back verification. Uncertain outcomes remain counted.
    """

    def __init__(
        self, *, coordinator: object, exporter: VerifiedAssetArchiveExporter,
        quota_admission: QuotaAdmissionService | None = None,
        usage_snapshot_loader: Callable[[], object] | None = None,
        clock: Callable[[], datetime] | None = None,
        max_settlement_attempts: int = 3,
    ) -> None:
        required = ("execute", "record_store", "object_executor", "project_registration", "project_id")
        if coordinator is None or any(not hasattr(coordinator, name) for name in required):
            raise ValueError("coordinator does not expose the required lifecycle contract")
        if not isinstance(exporter, VerifiedAssetArchiveExporter):
            raise ValueError("exporter must be a VerifiedAssetArchiveExporter")
        backend = coordinator.object_executor.backend
        if exporter.backend is not backend:
            raise ValueError("archive exporter and lifecycle coordinator must share the exact binary backend")
        registration = coordinator.project_registration
        if registration is None or registration.project_id != coordinator.project_id:
            raise ValueError("archive-before-delete requires a matching trusted project registration")
        if exporter.provider_id != backend.provider_id:
            raise ValueError("archive exporter provider does not match lifecycle binary provider")
        if quota_admission is not None:
            if not isinstance(quota_admission, QuotaAdmissionService):
                raise ValueError("quota_admission must be a QuotaAdmissionService")
            if quota_admission.store.project_id != coordinator.project_id:
                raise ValueError("archive quota ledger must belong to the registered project")
            if not callable(usage_snapshot_loader):
                raise ValueError("quota-aware archive export requires a trusted usage_snapshot_loader")
        if clock is not None and not callable(clock):
            raise ValueError("clock must be callable")
        if isinstance(max_settlement_attempts, bool) or not isinstance(max_settlement_attempts, int) or max_settlement_attempts < 1:
            raise ValueError("max_settlement_attempts must be a positive integer")
        self.coordinator = coordinator
        self.exporter = exporter
        self.project_id = coordinator.project_id
        self.project_registration = registration
        self.quota_admission = quota_admission
        self.usage_snapshot_loader = usage_snapshot_loader
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.max_settlement_attempts = max_settlement_attempts

    @staticmethod
    def _validate_archive_path(path: str, registration: object) -> None:
        if (
            not isinstance(path, str) or not path or path.startswith("/")
            or "\\" in path or "\x00" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or path.split("/")[0].lower() == ".git"
        ):
            raise ValueError("archive_path must be a safe repository-relative POSIX path")
        if not any(
            path == root or path.startswith(root.rstrip("/") + "/")
            for root in registration.required_paths
        ):
            raise ValueError("archive_path is outside the project's registered required paths")

    def _archive_operation_id(self, operation_id: str) -> str:
        digest = hashlib.sha256(
            f"{self.project_id}:{operation_id}".encode("utf-8")
        ).hexdigest()
        return f"archive-{digest}"

    def _reserve_archive(self, operation_id: str, size_bytes: int, digest: str) -> None:
        admission_service = self.quota_admission
        if admission_service is None:
            return
        store = admission_service.store
        stored = store.load()
        existing = None if stored is None else next(
            (item for item in stored.ledger.reservations if item.operation_id == operation_id),
            None,
        )
        if existing is not None:
            if existing.size_bytes != size_bytes:
                raise ArchiveBeforeDeleteError("archive reservation size changed for this operation")
            if existing.status == QuotaReservationStatus.COMMITTED:
                expected = f"archive-sha256:{digest};size:{size_bytes}"
                if existing.resolution_evidence != expected:
                    raise ArchiveBeforeDeleteError("committed archive reservation evidence does not match this ZIP")
                return
            if existing.status == QuotaReservationStatus.RECONCILIATION_REQUIRED:
                raise ArchiveBeforeDeleteError("archive reservation requires reconciliation before retry")
            if existing.status != QuotaReservationStatus.RESERVED:
                raise ArchiveBeforeDeleteError("archive quota operation was already resolved differently")
            return
        result = admission_service.admit(
            operation_id, size_bytes, snapshot=self.usage_snapshot_loader(),
            now=self.clock(),
        )
        if result.already_reserved:
            raise ArchiveBeforeDeleteError("archive reservation already exists and requires reconciliation")

    def _resolve_archive(self, operation_id: str, *, digest: str, size_bytes: int) -> None:
        if self.quota_admission is None:
            return
        store = self.quota_admission.store
        evidence = f"archive-sha256:{digest};size:{size_bytes}"
        last_error = None
        with self.quota_admission.mutation_guard:
            for _ in range(self.max_settlement_attempts):
                stored = store.load()
                if stored is None:
                    raise ArchiveBeforeDeleteError("archive quota ledger is missing after ZIP verification")
                current = next(
                    (item for item in stored.ledger.reservations if item.operation_id == operation_id),
                    None,
                )
                if current is None or current.size_bytes != size_bytes:
                    raise ArchiveBeforeDeleteError("verified archive has no matching durable quota reservation")
                if current.status == QuotaReservationStatus.COMMITTED:
                    if current.resolution_evidence != evidence:
                        raise ArchiveBeforeDeleteError("archive quota commitment has different verification evidence")
                    return
                if current.status != QuotaReservationStatus.RESERVED:
                    raise ArchiveBeforeDeleteError("archive reservation is not eligible for commitment")
                updated = stored.ledger.resolve(
                    operation_id, outcome=QuotaReservationStatus.COMMITTED,
                    resolved_at=self.clock(), evidence=evidence,
                )
                try:
                    store.update(
                        updated, expected_sha=stored.blob_sha,
                        message=f"Commit verified archive quota: {operation_id}",
                    )
                    return
                except (QuotaLedgerConflictError, QuotaLedgerRemoteError) as exc:
                    last_error = exc
        raise ArchiveBeforeDeleteError(
            "verified archive quota commitment could not be confirmed; source deletion is blocked"
        ) from last_error

    def _mark_archive_uncertain(self, operation_id: str) -> None:
        if self.quota_admission is None:
            return
        store = self.quota_admission.store
        with self.quota_admission.mutation_guard:
            for _ in range(self.max_settlement_attempts):
                stored = store.load()
                if stored is None:
                    return
                current = next(
                    (item for item in stored.ledger.reservations if item.operation_id == operation_id),
                    None,
                )
                if current is None or current.status != QuotaReservationStatus.RESERVED:
                    return
                updated = stored.ledger.mark_reconciliation_required(operation_id)
                try:
                    store.update(
                        updated, expected_sha=stored.blob_sha,
                        message=f"Reconcile uncertain archive quota: {operation_id}",
                    )
                    return
                except (QuotaLedgerConflictError, QuotaLedgerRemoteError):
                    continue

    def execute(
        self, *, asset_id: str, target: AssetStatus, operation_id: str,
        expected_asset_revision: int, reason: str, actor, at,
        creator_approval=None, archive_path: str | None = None,
    ):
        arguments = dict(
            asset_id=asset_id, target=target, operation_id=operation_id,
            expected_asset_revision=expected_asset_revision, reason=reason,
            actor=actor, at=at, creator_approval=creator_approval,
        )
        if archive_path is None:
            return self.coordinator.execute(**arguments)
        if target is not AssetStatus.PERMANENTLY_DELETED:
            raise ValueError("archive_path is only valid for permanent deletion")
        self._validate_archive_path(archive_path, self.project_registration)
        stored = self.coordinator.record_store.load()
        if stored is None:
            raise ArchiveBeforeDeleteError("asset record does not exist; no archive or deletion was attempted")
        record = stored.record
        if record.project_id != self.project_id or record.asset_id != asset_id:
            raise ArchiveBeforeDeleteError("loaded asset record does not match the requested project and Asset ID")
        if record.revision != expected_asset_revision:
            raise ArchiveBeforeDeleteError("asset revision changed; no archive or deletion was attempted")
        if record.status not in {AssetStatus.ACTIVE, AssetStatus.TRASH}:
            raise ArchiveBeforeDeleteError("only active or historical Trash records can be exported for cleanup")

        archive_operation_id = self._archive_operation_id(operation_id)
        reservation_started = False

        def reserve_exact_archive(size_bytes: int, digest: str) -> None:
            nonlocal reservation_started
            if self.quota_admission is None:
                return
            self._reserve_archive(archive_operation_id, size_bytes, digest)
            reservation_started = True

        try:
            verified_archive = self.exporter.export(
                [record], archive_path=archive_path, operation_id=operation_id,
                before_create=reserve_exact_archive,
            )
            if self.quota_admission is not None:
                self._resolve_archive(
                    archive_operation_id, digest=verified_archive.sha256,
                    size_bytes=verified_archive.size_bytes,
                )
        except Exception:
            if reservation_started:
                self._mark_archive_uncertain(archive_operation_id)
            raise

        lifecycle_result = self.coordinator.execute(**arguments)
        return ArchiveDeletionResult(archive=verified_archive, lifecycle_result=lifecycle_result)
