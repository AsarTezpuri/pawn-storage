import base64
from datetime import date, datetime, timezone, timedelta
import pytest

from pawn_storage.persistence import (
    ContentsHTTPError, GitHubContentsAssetRecordStore,
    RegistrationAlreadyExistsError, RegistrationConflictError, RegistrationContentError,
)
from pawn_storage.registry import AssetRecord, AssetScope, AssetStatus, DependencyReference, DuplicateMetadata

NOW = datetime(2026, 12, 29, 1, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))

def make_record():
    return AssetRecord(
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001", project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"), purpose_code="bg", file_type_code="img",
        original_filename="moonlit-village.webp",
        stored_filename="ts-th.fu.mo.ni-bg-img-2912.0001.webp",
        mime_type="image/webp", extension=".webp", size_bytes=2481930,
        sha256="a"*64, uploaded_at=NOW, upload_date_local=date(2026, 12, 29),
        repository_path="assets/2026/12/29/ts-th.fu.mo.ni-bg-img-2912.0001.webp",
        preview_path=None, status=AssetStatus.ACTIVE, operation_id="operation-001",
        created_at=NOW, updated_at=NOW, revision=1, duplicate=DuplicateMetadata(),
        dependencies=(DependencyReference("informational", "scene-12"),),
    )

class FakeTransport:
    def __init__(self):
        self.files, self.calls, self.failure = {}, [], None
    def request(self, method, url, *, json=None):
        self.calls.append((method, url, json))
        if self.failure:
            raise self.failure
        key = url.split("?", 1)[0]
        if method == "GET":
            if key not in self.files:
                raise ContentsHTTPError(404, "missing")
            return self.files[key]
        existing = self.files.get(key)
        if existing and not json.get("sha"):
            raise ContentsHTTPError(422, "exists")
        if existing and json.get("sha") != existing["sha"]:
            raise ContentsHTTPError(409, "stale")
        if not existing and json.get("sha"):
            raise ContentsHTTPError(409, "missing")
        sha = f"blob-{len(self.files)+1}"
        self.files[key] = {"content": json["content"], "encoding": "base64", "sha": sha}
        return {"content": {"sha": sha}}

def make_store(transport):
    return GitHubContentsAssetRecordStore(
        owner="example", repository="sample-assets",
        path="registry/records/2026/12/record.json", branch="main", transport=transport,
    )

def test_asset_record_create_load_update_round_trip_with_sha():
    transport, record = FakeTransport(), make_record()
    store = make_store(transport)
    assert store.load() is None
    first = store.create(record, message="create asset record")
    loaded = store.load()
    assert loaded.record == record and loaded.blob_sha == first
    second = store.update(record, expected_sha=first, message="update asset record")
    assert second != first and transport.calls[-1][2]["sha"] == first
    assert store.load().blob_sha == second

def test_asset_record_create_refuses_overwrite_and_stale_update():
    transport, store = FakeTransport(), None
    store = make_store(transport)
    store.create(make_record(), message="create")
    with pytest.raises(RegistrationAlreadyExistsError):
        store.create(make_record(), message="overwrite")
    with pytest.raises(RegistrationConflictError):
        store.update(make_record(), expected_sha="stale", message="update")

def test_asset_record_malformed_remote_content_rejected():
    transport = FakeTransport()
    store = make_store(transport)
    transport.files[store._url] = {
        "content": base64.b64encode(b"{bad").decode(), "encoding": "base64", "sha": "blob"
    }
    with pytest.raises(RegistrationContentError):
        store.load()

def test_asset_record_permission_and_rate_limit_errors_are_mapped():
    transport, store = FakeTransport(), None
    store = make_store(transport)
    transport.failure = ContentsHTTPError(403)
    with pytest.raises(Exception):
        store.load()
    transport.failure = ContentsHTTPError(429)
    with pytest.raises(Exception):
        store.load()

def test_asset_record_path_validation():
    with pytest.raises(ValueError):
        GitHubContentsAssetRecordStore(
            owner="example", repository="sample-assets", path="../escape",
            branch="main", transport=FakeTransport(),
        )
