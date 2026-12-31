from base64 import b64encode
from datetime import date, datetime, timezone, timedelta
import hashlib
import json

import pytest

from pawn_storage.project import ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy
from pawn_storage.registry import AssetRecord, AssetScope, AssetStatus, DuplicateMetadata
from pawn_storage.repository_inventory import GitHubRepositoryInventoryLoader, RepositoryInventoryError


NOW = datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc)


def make_registration():
    return ProjectRegistration(
        project_id="talesmith", project_code="ts",
        repository_owner="TasavvurSmith", repository_name="ResourceMason-TS",
        default_branch="main",
        required_paths=("assets", "previews", "registry/records", "operations/bulk-results", "final-videos", "operations"),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata", allowed_purpose_codes=("bg", "fu"),
        allowed_file_type_codes=("img", "vid"), status=ProjectStatus.ACTIVE,
        created_at=NOW, updated_at=NOW,
    )


def make_record(source=b"a" * 100, preview=b"p" * 20):
    return AssetRecord(
        asset_id="ts-th.fu.mo.ni-bg-img-3112.0001", project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"), purpose_code="bg",
        file_type_code="img", original_filename="scene.webp",
        stored_filename="scene.webp", mime_type="image/webp", extension=".webp",
        size_bytes=len(source), sha256=hashlib.sha256(source).hexdigest(),
        uploaded_at=NOW, upload_date_local=date(2026, 12, 31),
        repository_path="assets/scene.webp", preview_path="previews/scene.webp",
        preview_size_bytes=len(preview), preview_sha256=hashlib.sha256(preview).hexdigest(),
        status=AssetStatus.ACTIVE, operation_id="upload-001",
        created_at=NOW, updated_at=NOW, duplicate=DuplicateMetadata(),
    )


class FakeTransport:
    def __init__(self, files, *, truncated=False):
        self.files = files
        self.truncated = truncated
        self.calls = []
        self.blobs = {
            hashlib.sha1(content).hexdigest(): content
            for content in files.values()
        }

    def request(self, method, url, *, json=None):
        self.calls.append((method, url))
        if "/git/trees/" in url:
            entries = []
            for path, content in self.files.items():
                sha = hashlib.sha1(content).hexdigest()
                entries.append({"path": path, "type": "blob", "size": len(content), "sha": sha})
            return {"sha": "tree-verified-commit", "truncated": self.truncated, "tree": entries}
        if "/git/blobs/" in url:
            sha = url.rsplit("/", 1)[-1]
            raw = self.blobs[sha]
            return {"encoding": "base64", "content": b64encode(raw).decode("ascii")}
        raise AssertionError(f"unexpected URL {url}")


def make_loader(files, **kwargs):
    transport = FakeTransport(files, **kwargs)
    loader = GitHubRepositoryInventoryLoader(
        transport=transport, registration=make_registration(),
        asset_root="assets", preview_root="previews",
        registry_root="registry/records", archive_root="operations/bulk-results",
        final_video_root="final-videos", clock=lambda: NOW,
    )
    return loader, transport


def test_measures_all_categories_from_one_complete_verified_git_tree():
    record = make_record()
    record_path = "registry/records/asset-001.json"
    files = {
        "assets/scene.webp": b"a" * 100,
        "previews/scene.webp": b"p" * 20,
        record_path: record.to_json().encode(),
        "operations/bulk-results/cleanup.zip": b"z" * 40,
        "final-videos/final.mp4": b"v" * 60,
        "operations/audit.json": b"m" * 5,
    }
    loader, transport = make_loader(files)
    snapshot = loader.load()
    assert snapshot.active_asset_bytes == 100
    assert snapshot.trash_asset_bytes == 0
    assert snapshot.preview_bytes == 20
    assert snapshot.archive_bytes == 40
    assert snapshot.final_video_bytes == 60
    assert snapshot.metadata_bytes == len(files[record_path]) + 5
    assert snapshot.measured_bytes == 225 + len(files[record_path])
    assert snapshot.source_ref == "git-tree:tree-verified-commit"
    assert len([call for call in transport.calls if "/git/trees/" in call[1]]) == 1


def test_counts_historical_trash_source_bytes_without_allowing_new_trash_writes():
    record = make_record()
    record = AssetRecord.from_dict({**record.to_dict(), "status": "trash"})
    files = {
        "assets/scene.webp": b"a" * 100,
        "previews/scene.webp": b"p" * 20,
        "registry/records/asset.json": record.to_json().encode(),
    }
    snapshot = make_loader(files)[0].load()
    assert snapshot.active_asset_bytes == 0
    assert snapshot.trash_asset_bytes == 100


def test_incomplete_tree_fails_closed():
    record = make_record()
    files = {
        "assets/scene.webp": b"a" * 100,
        "previews/scene.webp": b"p" * 20,
        "registry/records/asset.json": record.to_json().encode(),
    }
    loader, _ = make_loader(files, truncated=True)
    with pytest.raises(RepositoryInventoryError, match="incomplete"):
        loader.load()


def test_unregistered_or_unindexed_asset_and_missing_preview_fail_closed():
    record = make_record()
    files = {
        "assets/scene.webp": b"a" * 100,
        "previews/scene.webp": b"p" * 19,
        "registry/records/asset.json": record.to_json().encode(),
    }
    loader, _ = make_loader(files)
    with pytest.raises(RepositoryInventoryError, match="preview"):
        loader.load()


def test_registry_project_mismatch_fails_closed():
    record = make_record()
    wrong = AssetRecord.from_dict({**record.to_dict(), "project_id": "other-project"})
    files = {
        "assets/scene.webp": b"a" * 100,
        "previews/scene.webp": b"p" * 20,
        "registry/records/asset.json": wrong.to_json().encode(),
    }
    loader, _ = make_loader(files)
    with pytest.raises(RepositoryInventoryError, match="different project"):
        loader.load()
