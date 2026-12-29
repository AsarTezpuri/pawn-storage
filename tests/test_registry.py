from dataclasses import FrozenInstanceError
from datetime import date, datetime, timezone, timedelta
import pytest

from pawn_storage.registry import (
    AssetRecord,
    AssetScope,
    AssetStatus,
    DependencyReference,
    DuplicateMetadata,
)


NOW = datetime(2026, 12, 29, 1, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))


def make_record(**changes):
    values = dict(
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
        project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"),
        purpose_code="bg",
        file_type_code="img",
        original_filename="moonlit-village.webp",
        stored_filename="ts-th.fu.mo.ni-bg-img-2912.0001.webp",
        mime_type="image/webp",
        extension=".webp",
        size_bytes=2481930,
        sha256="A" * 64,
        uploaded_at=NOW,
        upload_date_local=date(2026, 12, 29),
        repository_path="assets/2026/12/29/ts-th.fu.mo.ni-bg-img-2912.0001.webp",
        preview_path="previews/2026/12/29/ts-th.fu.mo.ni-bg-img-2912.0001.webp",
        preview_size_bytes=128000,
        preview_sha256="c" * 64,
        status=AssetStatus.ACTIVE,
        operation_id="operation-001",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        duplicate=DuplicateMetadata(),
        dependencies=(DependencyReference("informational", "scene-12"),),
    )
    values.update(changes)
    return AssetRecord(**values)



@pytest.mark.parametrize("kind", ["scene", "asset", "", None])
def test_dependency_reference_rejects_unapproved_kinds(kind):
    with pytest.raises(ValueError, match="dependency kind"):
        DependencyReference(kind, "scene-12")


@pytest.mark.parametrize("reference_id", ["scene-12", "not-an-asset-id", "../bad"])
def test_blocking_dependency_requires_canonical_asset_id(reference_id):
    with pytest.raises(ValueError, match="valid TS-assets Asset ID"):
        DependencyReference("blocking", reference_id)


def test_informational_and_external_dependency_ids_can_be_non_asset_references():
    assert DependencyReference("informational", "scene-12").kind == "informational"
    assert DependencyReference("external", "remote-project:asset-01").kind == "external"


def test_valid_record_round_trips_through_dict_and_json():
    record = make_record()
    assert AssetRecord.from_dict(record.to_dict()) == record
    assert AssetRecord.from_json(record.to_json()) == record
    assert record.sha256 == "a" * 64


def test_json_is_deterministic_and_preserves_unicode_values():
    record = make_record(original_filename="چاند.webp")
    assert record.to_json() == record.to_json()
    assert "چاند.webp" in record.to_json()


def test_record_is_immutable():
    record = make_record()
    with pytest.raises(FrozenInstanceError):
        record.revision = 2


@pytest.mark.parametrize(
    "changes",
    [
        {"asset_id": "ts-th.fu.mo.ni-ch-img-2912.0001"},
        {"asset_id": "ts-th.fu.mo.ni-bg-vid-2912.0001"},
        {"asset_id": "ts-th.fu.mo.ni-bg-img-3012.0001"},
        {"scope": AssetScope("story", "th.fu.mo.xi")},
        {"scope": AssetScope("shared", "sh")},
        {"purpose_code": "ch"},
        {"file_type_code": "vid"},
    ],
)
def test_rejects_asset_id_cross_field_mismatches(changes):
    with pytest.raises(ValueError):
        make_record(**changes)


def test_shared_scope_requires_shared_asset_id():
    record = make_record(
        asset_id="ts-sh-bg-img-2912.0001",
        scope=AssetScope("shared", "sh"),
    )
    assert record.scope.kind == "shared"


@pytest.mark.parametrize(
    "changes",
    [
        {"size_bytes": -1},
        {"size_bytes": True},
        {"revision": 0},
        {"revision": True},
        {"sha256": "xyz"},
        {"sha256": "a" * 63},
        {"mime_type": "image"},
        {"extension": "webp"},
        {"status": "active"},
        {"operation_id": "../bad"},
        {"original_filename": "folder/file.webp"},
    ],
)
def test_rejects_invalid_scalar_fields(changes):
    with pytest.raises(ValueError):
        make_record(**changes)


@pytest.mark.parametrize(
    "path",
    ["/absolute/file.webp", "../file.webp", "assets/../file.webp", "assets\\file.webp", "C:/file.webp"],
)
def test_rejects_unsafe_repository_paths(path):
    with pytest.raises(ValueError):
        make_record(repository_path=path)


def test_rejects_unsafe_preview_path():
    with pytest.raises(ValueError):
        make_record(preview_path="../preview.webp")


def test_requires_timezone_aware_timestamps():
    with pytest.raises(ValueError):
        make_record(uploaded_at=datetime(2026, 12, 29, 1, 30))


def test_rejects_updated_before_created():
    with pytest.raises(ValueError):
        make_record(updated_at=NOW - timedelta(seconds=1))


def test_rejects_duplicate_dependency_references():
    dep = DependencyReference("informational", "scene-12")
    with pytest.raises(ValueError):
        make_record(dependencies=(dep, dep))


def test_rejects_unknown_schema_version_and_unknown_fields():
    data = make_record().to_dict()
    data["schema_version"] = 2
    with pytest.raises(ValueError):
        AssetRecord.from_dict(data)

    data = make_record().to_dict()
    data["unrecognized"] = "value"
    with pytest.raises(ValueError):
        AssetRecord.from_dict(data)


def test_rejects_invalid_json():
    with pytest.raises(ValueError):
        AssetRecord.from_json("{not-json")



@pytest.mark.parametrize("kind", [None, [], {}, "project"])
def test_scope_rejects_invalid_kind_values(kind):
    with pytest.raises(ValueError):
        AssetScope(kind, "th.fu")


@pytest.mark.parametrize("schema_version", [True, 1.0, "1", 2])
def test_rejects_non_integer_or_unsupported_schema_versions(schema_version):
    with pytest.raises(ValueError):
        make_record(schema_version=schema_version)

    data = make_record().to_dict()
    data["schema_version"] = schema_version
    with pytest.raises(ValueError):
        AssetRecord.from_dict(data)


def test_rejects_non_asset_scope_object():
    with pytest.raises(ValueError):
        make_record(scope={"kind": "story", "story_code": "th.fu"})


def test_preview_size_is_required_exactly_when_preview_path_exists():
    from dataclasses import replace

    record = make_record(preview_path=None, preview_size_bytes=None, preview_sha256=None)
    with pytest.raises(ValueError, match="preview size and SHA-256 must be None"):
        replace(record, preview_size_bytes=1)
    with pytest.raises(ValueError, match="preview_size_bytes must be a non-negative"):
        replace(record, preview_path="previews/asset.webp", preview_size_bytes=None, preview_sha256="c" * 64)
    with pytest.raises(ValueError, match="preview_sha256 must be a 64-character"):
        replace(record, preview_path="previews/asset.webp", preview_size_bytes=7, preview_sha256=None)
    preview = replace(record, preview_path="previews/asset.webp", preview_size_bytes=7, preview_sha256="d" * 64)
    assert preview.to_dict()["preview_size_bytes"] == 7
    assert preview.to_dict()["preview_sha256"] == "d" * 64
    assert AssetRecord.from_json(preview.to_json()) == preview
