from datetime import date, datetime, timezone
import hashlib
import io
from zipfile import ZipFile

import pytest

from pawn_storage.asset_archive import (
    AssetArchiveError, AssetArchiveIntegrityError, VerifiedAssetArchiveExporter,
)
from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DuplicateMetadata,
)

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
