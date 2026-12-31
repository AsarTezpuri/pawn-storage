"""Orchestrate verified archive export before creator-approved permanent deletion.

The archive must be read back and verified before the lifecycle coordinator is
called. This service never performs deletion itself; all destructive work remains
inside the authenticated lifecycle coordinator.
"""
from __future__ import annotations

from dataclasses import dataclass

from .asset_archive import VerifiedAssetArchive, VerifiedAssetArchiveExporter
from .registry import AssetStatus


class ArchiveBeforeDeleteError(RuntimeError):
    """The archive-before-delete request could not be safely prepared."""


@dataclass(frozen=True, slots=True)
class ArchiveDeletionResult:
    archive: VerifiedAssetArchive
    lifecycle_result: object


class ArchiveBeforeDeleteService:
    """Trusted-host coordinator decorator for the optional export-before-delete path.

    Direct permanent deletion remains available when archive_path is omitted.
    When archive_path is supplied, this service snapshots the exact current
    registry record, exports it, verifies provider read-back, and only then
    delegates deletion with the caller's expected revision and creator approval.
    """

    def __init__(self, *, coordinator: object, exporter: VerifiedAssetArchiveExporter) -> None:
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
        self.coordinator = coordinator
        self.exporter = exporter
        self.project_id = coordinator.project_id
        self.project_registration = registration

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

    def execute(
        self,
        *,
        asset_id: str,
        target: AssetStatus,
        operation_id: str,
        expected_asset_revision: int,
        reason: str,
        actor,
        at,
        creator_approval=None,
        archive_path: str | None = None,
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

        verified_archive = self.exporter.export(
            [record], archive_path=archive_path, operation_id=operation_id,
        )
        # The lifecycle coordinator re-reads and revalidates the current revision,
        # creator approval, dependencies and exact provider absence before tombstoning.
        lifecycle_result = self.coordinator.execute(**arguments)
        return ArchiveDeletionResult(
            archive=verified_archive, lifecycle_result=lifecycle_result,
        )
