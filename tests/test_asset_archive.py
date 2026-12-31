from datetime import date, datetime, timezone
from types import SimpleNamespace
import hashlib
import io
from zipfile import ZipFile

import pytest

from pawn_storage.asset_archive import (
    AssetArchiveError, AssetArchiveIntegrityError, VerifiedAssetArchiveExporter,
)
from pawn_storage.archive_deletion import (
    ArchiveBeforeDeleteError, ArchiveBeforeDeleteService,
)
from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DuplicateMetadata,
)
from pawn_storage.quota_admission import MeasuredUsageSnapshot, QuotaAdmissionService, QuotaExceededError
from pawn_storage.quota_reservations import QuotaReservationLedger, QuotaReservationStatus

NOW = datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)


def make_record(**changes):
    data = dict(
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001", project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"), purpose_code="bg",
        file_type_code="img", original_filename="scene.webp",
        stored_filename="scene.webp", mime_type="image/webp", extension=".webp",
        size_bytes=4, sha256=hashlib.sha256(b"data").hexdigest(),
        uploaded_at=NOW, upload_date_local=date(2026, 12, 29),
        repository_path="assets/scene.webp", preview_path="previews/scene.webp",
        preview_size_bytes=3, preview_sha256=hashlib.sha256(b"prv").hexdigest(),
        status=AssetStatus.ACTIVE, operation_id="upload-op-0001",
        created_at=NOW, updated_at=NOW, revision=1, duplicate=DuplicateMetadata(),
    )
    data.update(changes)
    return AssetRecord(**data)


class FakeArchiveBackend:
    provider_id = "fake:assets@main"

    def __init__(self, values):
        self.values = dict(values)
        self.created = []
        self.deleted = []

    def read(self, path):
        if path not in self.values:
            raise FileNotFoundError(path)
        return self.values[path]

    def create(self, path, content, *, message):
        if path in self.values:
            raise FileExistsError(path)
        self.values[path] = content
        self.created.append(path)
        return type("Evidence", (), {
            "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()
        })()


def backend():
    return FakeArchiveBackend({
        "assets/scene.webp": b"data",
        "previews/scene.webp": b"prv",
    })


def test_archive_export_contains_original_preview_metadata_and_verified_manifest():
    store = backend()
    result = VerifiedAssetArchiveExporter(store).export(
        [make_record()], archive_path="operations/bulk-results/export-op-0001.zip",
        operation_id="export-op-0001",
    )
    assert result.provider_id == store.provider_id
    assert result.asset_ids == ("ts-th.fu.mo.ni-bg-img-2912.0001",)
    assert result.verification_method == "provider_readback_zip_crc_inventory_and_member_sha256"
    with ZipFile(io.BytesIO(store.read(result.archive_path))) as archive:
        assert archive.testzip() is None
        assert archive.read("assets/ts-th.fu.mo.ni-bg-img-2912.0001/original/scene.webp") == b"data"
        assert archive.read("assets/ts-th.fu.mo.ni-bg-img-2912.0001/preview/ts-th.fu.mo.ni-bg-img-2912.0001.preview") == b"prv"
        assert b'"repository_path":"assets/scene.webp"' in archive.read(
            "metadata/ts-th.fu.mo.ni-bg-img-2912.0001.json"
        )
        assert b'"asset_ids":["ts-th.fu.mo.ni-bg-img-2912.0001"]' in archive.read("manifest.json")
    assert store.deleted == []
    assert store.values["assets/scene.webp"] == b"data"
    assert store.values["previews/scene.webp"] == b"prv"



def test_archive_precreate_hook_receives_exact_size_and_digest_before_provider_write():
    store = backend()
    calls = []

    def reserve(size_bytes, sha256):
        calls.append((size_bytes, sha256))
        assert store.created == []

    result = VerifiedAssetArchiveExporter(store).export(
        [make_record()], archive_path="operations/bulk-results/export-op-0010.zip",
        operation_id="export-op-0010", before_create=reserve,
    )
    assert calls == [(result.size_bytes, result.sha256)]
    assert store.created == [result.archive_path]


def test_archive_precreate_hook_failure_prevents_provider_write_and_keeps_sources():
    store = backend()

    def reject(_size_bytes, _sha256):
        raise RuntimeError("quota reservation rejected")

    with pytest.raises(RuntimeError, match="quota reservation rejected"):
        VerifiedAssetArchiveExporter(store).export(
            [make_record()], archive_path="operations/bulk-results/export-op-0011.zip",
            operation_id="export-op-0011", before_create=reject,
        )
    assert store.created == []
    assert "operations/bulk-results/export-op-0011.zip" not in store.values
    assert store.values["assets/scene.webp"] == b"data"
    assert store.values["previews/scene.webp"] == b"prv"

def test_source_hash_mismatch_prevents_archive_creation_and_keeps_sources():
    store = backend()
    store.values["assets/scene.webp"] = b"evil"
    with pytest.raises(AssetArchiveIntegrityError, match="registered size/SHA-256"):
        VerifiedAssetArchiveExporter(store).export(
            [make_record()], archive_path="operations/bulk-results/export-op-0002.zip",
            operation_id="export-op-0002",
        )
    assert store.created == []
    assert "assets/scene.webp" in store.values
    assert "previews/scene.webp" in store.values


def test_archive_readback_corruption_never_reports_verified_export():
    class CorruptReadbackBackend(FakeArchiveBackend):
        def read(self, path):
            raw = super().read(path)
            if path.endswith(".zip"):
                return raw[:-1] + bytes([raw[-1] ^ 0xFF])
            return raw

    store = CorruptReadbackBackend({
        "assets/scene.webp": b"data", "previews/scene.webp": b"prv",
    })
    with pytest.raises(AssetArchiveIntegrityError):
        VerifiedAssetArchiveExporter(store).export(
            [make_record()], archive_path="operations/bulk-results/export-op-0003.zip",
            operation_id="export-op-0003",
        )
    assert "assets/scene.webp" in store.values
    assert "previews/scene.webp" in store.values


def test_archive_creation_uncertainty_fails_closed_without_source_deletion():
    class UncertainCreateBackend(FakeArchiveBackend):
        def create(self, path, content, *, message):
            raise TimeoutError("unknown provider outcome")

    store = UncertainCreateBackend({
        "assets/scene.webp": b"data", "previews/scene.webp": b"prv",
    })
    with pytest.raises(AssetArchiveError, match="source assets must remain untouched"):
        VerifiedAssetArchiveExporter(store).export(
            [make_record()], archive_path="operations/bulk-results/export-op-0004.zip",
            operation_id="export-op-0004",
        )
    assert store.values["assets/scene.webp"] == b"data"
    assert store.values["previews/scene.webp"] == b"prv"
    assert store.deleted == []



def test_archive_before_delete_verifies_archive_before_calling_lifecycle():
    store = backend()
    record = make_record()
    registration = SimpleNamespace(
        project_id="talesmith",
        required_paths=("assets", "previews", "registry", "operations"),
    )

    class RecordStore:
        def load(self):
            return SimpleNamespace(record=record)

    class Coordinator:
        project_id = "talesmith"
        project_registration = registration
        object_executor = SimpleNamespace(backend=store)
        record_store = RecordStore()

        def __init__(self):
            self.calls = []

        def execute(self, **kwargs):
            assert store.created == ["operations/bulk-results/export-op-0005.zip"]
            assert store.read("operations/bulk-results/export-op-0005.zip")
            self.calls.append(kwargs)
            return "deleted"

    coordinator = Coordinator()
    service = ArchiveBeforeDeleteService(
        coordinator=coordinator, exporter=VerifiedAssetArchiveExporter(store),
    )
    result = service.execute(
        asset_id=record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
        operation_id="export-op-0005", expected_asset_revision=record.revision,
        reason="creator-approved cleanup", actor=object(), at=NOW,
        creator_approval=object(), archive_path="operations/bulk-results/export-op-0005.zip",
    )
    assert result.archive.asset_ids == (record.asset_id,)
    assert result.lifecycle_result == "deleted"
    assert len(coordinator.calls) == 1
    assert store.values["assets/scene.webp"] == b"data"
    assert store.values["previews/scene.webp"] == b"prv"


def test_archive_before_delete_never_calls_lifecycle_when_export_verification_fails():
    class CorruptReadbackBackend(FakeArchiveBackend):
        def read(self, path):
            raw = super().read(path)
            if path.endswith(".zip"):
                return raw[:-1] + bytes([raw[-1] ^ 0xFF])
            return raw

    store = CorruptReadbackBackend({
        "assets/scene.webp": b"data", "previews/scene.webp": b"prv",
    })
    record = make_record()
    registration = SimpleNamespace(
        project_id="talesmith",
        required_paths=("assets", "previews", "registry", "operations"),
    )

    class RecordStore:
        def load(self):
            return SimpleNamespace(record=record)

    class Coordinator:
        project_id = "talesmith"
        project_registration = registration
        object_executor = SimpleNamespace(backend=store)
        record_store = RecordStore()

        def __init__(self):
            self.called = False

        def execute(self, **kwargs):
            self.called = True

    coordinator = Coordinator()
    service = ArchiveBeforeDeleteService(
        coordinator=coordinator, exporter=VerifiedAssetArchiveExporter(store),
    )
    with pytest.raises(AssetArchiveIntegrityError):
        service.execute(
            asset_id=record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
            operation_id="export-op-0006", expected_asset_revision=record.revision,
            reason="creator-approved cleanup", actor=object(), at=NOW,
            creator_approval=object(), archive_path="operations/bulk-results/export-op-0006.zip",
        )
    assert coordinator.called is False
    assert store.values["assets/scene.webp"] == b"data"
    assert store.values["previews/scene.webp"] == b"prv"


def test_archive_before_delete_rejects_stale_revision_before_export():
    store = backend()
    record = make_record()
    registration = SimpleNamespace(
        project_id="talesmith",
        required_paths=("assets", "previews", "registry", "operations"),
    )

    class RecordStore:
        def load(self):
            return SimpleNamespace(record=record)

    class Coordinator:
        project_id = "talesmith"
        project_registration = registration
        object_executor = SimpleNamespace(backend=store)
        record_store = RecordStore()

        def execute(self, **kwargs):
            raise AssertionError("stale record must not reach lifecycle execution")

    service = ArchiveBeforeDeleteService(
        coordinator=Coordinator(), exporter=VerifiedAssetArchiveExporter(store),
    )
    with pytest.raises(ArchiveBeforeDeleteError, match="revision changed"):
        service.execute(
            asset_id=record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
            operation_id="export-op-0007", expected_asset_revision=record.revision + 1,
            reason="creator-approved cleanup", actor=object(), at=NOW,
            creator_approval=object(), archive_path="operations/bulk-results/export-op-0007.zip",
        )
    assert store.created == []


def test_archive_export_retries_after_create_acknowledgement_loss_by_exact_readback():
    class LostCreateAckBackend(FakeArchiveBackend):
        def create(self, path, content, *, message):
            self.values[path] = content
            raise TimeoutError("provider committed but acknowledgement was lost")

    store = LostCreateAckBackend({
        "assets/scene.webp": b"data", "previews/scene.webp": b"prv",
    })
    exporter = VerifiedAssetArchiveExporter(store)
    result = exporter.export(
        [make_record()], archive_path="operations/bulk-results/export-op-0008.zip",
        operation_id="export-op-0008",
    )
    assert result.asset_ids == ("ts-th.fu.mo.ni-bg-img-2912.0001",)
    assert result.verification_method == "provider_readback_zip_crc_inventory_and_member_sha256"
    assert store.values["assets/scene.webp"] == b"data"
    assert store.values["previews/scene.webp"] == b"prv"



class _ArchiveQuotaGuard:
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        return False


class _ArchiveQuotaStore:
    project_id = "talesmith"

    def __init__(self):
        self.ledger = None
        self.blob_sha = "quota-0"
        self.revision = 0

    def load(self):
        if self.ledger is None:
            return None
        return SimpleNamespace(ledger=self.ledger, blob_sha=self.blob_sha)

    def create(self, ledger, *, message):
        self.ledger = ledger
        self.revision += 1
        self.blob_sha = f"quota-{self.revision}"
        return self.blob_sha

    def update(self, ledger, *, expected_sha, message):
        if expected_sha != self.blob_sha:
            from pawn_storage.quota_persistence import QuotaLedgerConflictError
            raise QuotaLedgerConflictError("stale quota ledger")
        self.ledger = ledger
        self.revision += 1
        self.blob_sha = f"quota-{self.revision}"
        return self.blob_sha


def _archive_quota(store_usage=0):
    quota_store = _ArchiveQuotaStore()
    admission = QuotaAdmissionService(
        quota_store, mutation_guard=_ArchiveQuotaGuard(),
    )
    snapshot_value = MeasuredUsageSnapshot(
        store_usage, 0, 0, "commit:inventory", NOW,
    )
    return admission, quota_store, lambda: snapshot_value


def _archive_delete_coordinator(store, record):
    registration = SimpleNamespace(
        project_id="talesmith",
        required_paths=("assets", "previews", "registry", "operations"),
    )

    class RecordStore:
        def load(self):
            return SimpleNamespace(record=record)

    class Coordinator:
        project_id = "talesmith"
        project_registration = registration
        object_executor = SimpleNamespace(backend=store)
        record_store = RecordStore()

        def __init__(self):
            self.calls = []

        def execute(self, **kwargs):
            self.calls.append(kwargs)
            return "deleted"

    return Coordinator()


def test_quota_aware_archive_reserves_exact_bytes_before_provider_create_and_commits_after_readback():
    store = backend()
    admission, quota_store, snapshot_loader = _archive_quota()
    record = make_record()

    class OrderedBackend(FakeArchiveBackend):
        def create(self, path, content, *, message):
            assert quota_store.ledger is not None
            reservation = quota_store.ledger.reservations[0]
            assert reservation.status is QuotaReservationStatus.RESERVED
            assert reservation.size_bytes == len(content)
            return super().create(path, content, message=message)

    ordered_store = OrderedBackend(store.values)
    coordinator = _archive_delete_coordinator(ordered_store, record)
    service = ArchiveBeforeDeleteService(
        coordinator=coordinator,
        exporter=VerifiedAssetArchiveExporter(ordered_store),
        quota_admission=admission,
        usage_snapshot_loader=snapshot_loader,
        clock=lambda: NOW,
    )
    result = service.execute(
        asset_id=record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
        operation_id="quota-archive-0001", expected_asset_revision=record.revision,
        reason="creator-approved cleanup", actor=object(), at=NOW,
        creator_approval=object(), archive_path="operations/bulk-results/quota-archive-0001.zip",
    )
    reservation = quota_store.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.COMMITTED
    assert reservation.size_bytes == result.archive.size_bytes
    assert reservation.resolution_evidence == (
        f"archive-sha256:{result.archive.sha256};size:{result.archive.size_bytes}"
    )
    assert len(coordinator.calls) == 1


def test_quota_full_blocks_archive_create_and_permanent_deletion():
    store = backend()
    admission, quota_store, snapshot_loader = _archive_quota(800_000_000)
    record = make_record()
    coordinator = _archive_delete_coordinator(store, record)
    service = ArchiveBeforeDeleteService(
        coordinator=coordinator,
        exporter=VerifiedAssetArchiveExporter(store),
        quota_admission=admission,
        usage_snapshot_loader=snapshot_loader,
        clock=lambda: NOW,
    )
    with pytest.raises(QuotaExceededError):
        service.execute(
            asset_id=record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
            operation_id="quota-archive-0002", expected_asset_revision=record.revision,
            reason="creator-approved cleanup", actor=object(), at=NOW,
            creator_approval=object(), archive_path="operations/bulk-results/quota-archive-0002.zip",
        )
    assert store.created == []
    assert coordinator.calls == []
    assert quota_store.ledger is None


def test_uncertain_archive_write_keeps_quota_reserved_for_reconciliation():
    class UncertainCreateBackend(FakeArchiveBackend):
        def create(self, path, content, *, message):
            raise TimeoutError("unknown provider outcome")

    store = UncertainCreateBackend({
        "assets/scene.webp": b"data", "previews/scene.webp": b"prv",
    })
    admission, quota_store, snapshot_loader = _archive_quota()
    record = make_record()
    coordinator = _archive_delete_coordinator(store, record)
    service = ArchiveBeforeDeleteService(
        coordinator=coordinator,
        exporter=VerifiedAssetArchiveExporter(store),
        quota_admission=admission,
        usage_snapshot_loader=snapshot_loader,
        clock=lambda: NOW,
    )
    with pytest.raises(AssetArchiveError, match="source assets must remain untouched"):
        service.execute(
            asset_id=record.asset_id, target=AssetStatus.PERMANENTLY_DELETED,
            operation_id="quota-archive-0003", expected_asset_revision=record.revision,
            reason="creator-approved cleanup", actor=object(), at=NOW,
            creator_approval=object(), archive_path="operations/bulk-results/quota-archive-0003.zip",
        )
    reservation = quota_store.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert store.values["assets/scene.webp"] == b"data"
    assert coordinator.calls == []
