from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib

import pytest

from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DuplicateMetadata,
)
from pawn_storage.binary_store import BinaryObjectNotFoundError
from pawn_storage.retrieval import (
    AssetBinaryMissingError, AssetIntegrityError, AssetRecordNotFoundError,
    AssetRetrievalError, AssetUnavailableError, VerifiedAssetRetrievalService,
)


NOW = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
ASSET_ID = "ts-th.fu.mo.ni-bg-img-2912.0001"


def make_record(**changes):
    values = dict(
        asset_id=ASSET_ID, project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"), purpose_code="bg",
        file_type_code="img", original_filename="scene.webp",
        stored_filename="scene.webp", mime_type="image/webp", extension=".webp",
        size_bytes=4, sha256=hashlib.sha256(b"data").hexdigest(),
        uploaded_at=NOW, upload_date_local=date(2026, 12, 29),
        repository_path="assets/scene.webp", preview_path="previews/scene.webp",
        preview_size_bytes=3, preview_sha256=hashlib.sha256(b"prv").hexdigest(),
        status=AssetStatus.ACTIVE, operation_id="upload-op-0001",
        created_at=NOW, updated_at=NOW, revision=1,
        duplicate=DuplicateMetadata(),
    )
    values.update(changes)
    return AssetRecord(**values)


@dataclass(frozen=True)
class StoredRecord:
    record: AssetRecord
    blob_sha: str = "record-sha"


class MemoryRecordStore:
    def __init__(self, record):
        self.record = record

    def load(self):
        return None if self.record is None else StoredRecord(self.record)


class MemoryBinaryReader:
    def __init__(self, values):
        self.values = dict(values)
        self.read_calls = []

    def read(self, path):
        self.read_calls.append(path)
        if path not in self.values:
            raise BinaryObjectNotFoundError(path)
        return self.values[path]


def make_service(record=None, values=None):
    record = make_record() if record is None else record
    backend = MemoryBinaryReader(
        {"assets/scene.webp": b"data", "previews/scene.webp": b"prv"}
        if values is None else values
    )
    stores = {ASSET_ID: MemoryRecordStore(record)}
    resolved = []

    def resolver(asset_id):
        resolved.append(asset_id)
        return stores.get(asset_id, MemoryRecordStore(None))

    service = VerifiedAssetRetrievalService(
        project_id="talesmith", project_code="ts",
        required_paths=("assets", "previews"),
        record_store_resolver=resolver, binary_store=backend,
    )
    return service, backend, resolved


def test_retrieval_returns_original_and_requested_preview_after_hash_verification():
    service, backend, resolved = make_service()

    receipt = service.retrieve(ASSET_ID, include_preview=True)

    assert receipt.record.asset_id == ASSET_ID
    assert receipt.content == b"data"
    assert receipt.preview_content == b"prv"
    assert backend.read_calls == ["assets/scene.webp", "previews/scene.webp"]
    assert resolved == [ASSET_ID]


def test_retrieval_skips_preview_read_when_not_requested():
    service, backend, _ = make_service()

    receipt = service.retrieve(ASSET_ID)

    assert receipt.content == b"data"
    assert receipt.preview_content is None
    assert backend.read_calls == ["assets/scene.webp"]


def test_trash_requires_explicit_allow_trash():
    record = make_record(status=AssetStatus.TRASH)
    service, backend, _ = make_service(record)

    with pytest.raises(AssetUnavailableError, match="explicit allow_trash"):
        service.retrieve(ASSET_ID)

    receipt = service.retrieve(ASSET_ID, allow_trash=True)
    assert receipt.content == b"data"
    assert backend.read_calls == ["assets/scene.webp"]


def test_permanently_deleted_asset_is_never_retrievable():
    service, backend, _ = make_service(make_record(status=AssetStatus.PERMANENTLY_DELETED))

    with pytest.raises(AssetUnavailableError, match="permanently deleted"):
        service.retrieve(ASSET_ID, allow_trash=True)

    assert backend.read_calls == []


def test_cross_project_record_is_rejected_before_binary_read():
    service, backend, _ = make_service(make_record(project_id="another-project"))

    with pytest.raises(AssetRetrievalError, match="belongs to another project"):
        service.retrieve(ASSET_ID)

    assert backend.read_calls == []


def test_asset_id_with_another_project_code_is_rejected_before_record_resolution():
    service, backend, resolved = make_service()

    with pytest.raises(AssetRetrievalError, match="another project code"):
        service.retrieve("xx-th.fu.mo.ni-bg-img-2912.0001")

    assert resolved == []
    assert backend.read_calls == []


def test_registry_path_outside_project_required_roots_is_rejected_before_binary_read():
    service, backend, _ = make_service(make_record(repository_path="private/scene.webp"))

    with pytest.raises(AssetRetrievalError, match="outside this project's registered paths"):
        service.retrieve(ASSET_ID)

    assert backend.read_calls == []


def test_original_and_preview_hash_mismatches_are_rejected():
    service, backend, _ = make_service(values={
        "assets/scene.webp": b"tampered",
        "previews/scene.webp": b"prv",
    })

    with pytest.raises(AssetIntegrityError, match="original bytes"):
        service.retrieve(ASSET_ID)

    service, backend, _ = make_service(values={
        "assets/scene.webp": b"data",
        "previews/scene.webp": b"bad",
    })
    with pytest.raises(AssetIntegrityError, match="preview bytes"):
        service.retrieve(ASSET_ID, include_preview=True)


def test_missing_binary_is_reported_as_registry_integrity_gap():
    service, backend, _ = make_service(values={"previews/scene.webp": b"prv"})

    with pytest.raises(AssetBinaryMissingError, match="original object is missing"):
        service.retrieve(ASSET_ID)


def test_invalid_asset_id_is_rejected_before_record_store_resolution():
    service, backend, resolved = make_service()

    with pytest.raises(ValueError):
        service.retrieve("../../secrets")

    assert resolved == []
    assert backend.read_calls == []


def test_missing_registry_record_is_reported_without_binary_access():
    service, backend, _ = make_service()
    service.record_store_resolver = lambda asset_id: MemoryRecordStore(None)

    with pytest.raises(AssetRecordNotFoundError, match="record does not exist"):
        service.retrieve(ASSET_ID)

    assert backend.read_calls == []



def test_asset_id_with_another_project_code_is_rejected_before_record_resolution():
    service, backend, resolved = make_service()
    foreign_id = ASSET_ID.replace("ts-", "other-")

    with pytest.raises(AssetRetrievalError, match="another project code"):
        service.retrieve(foreign_id)

    assert resolved == []
    assert backend.read_calls == []


def test_registry_original_path_outside_project_roots_is_rejected_before_binary_read():
    record = make_record(repository_path="other-project/assets/scene.webp")
    service, backend, _ = make_service(record)

    with pytest.raises(AssetRetrievalError, match="outside this project's registered paths"):
        service.retrieve(ASSET_ID)

    assert backend.read_calls == []


def test_registry_preview_path_outside_project_roots_is_rejected_before_binary_read():
    record = make_record(preview_path="other-project/previews/scene.webp")
    service, backend, _ = make_service(record)

    with pytest.raises(AssetRetrievalError, match="outside this project's registered paths"):
        service.retrieve(ASSET_ID, include_preview=True)

    assert backend.read_calls == []
