from datetime import date, datetime, timezone

import pytest

from pawn_storage.dependency_graph import (
    BlockingDependencyError, DependencyCycleError, DependencyGraph,
    DependencyGraphError, MissingBlockingDependencyError,
)
from pawn_storage.registry import (
    AssetRecord, AssetScope, AssetStatus, DependencyReference, DuplicateMetadata,
)


STAMP = datetime(2026, 12, 29, tzinfo=timezone.utc)


def make_record(serial: str, *, status=AssetStatus.ACTIVE, dependencies=()):
    asset_id = f"ts-th.fu.mo.ni-bg-img-2912.{serial}"
    return AssetRecord(
        asset_id=asset_id, project_id="talesmith",
        scope=AssetScope("story", "th.fu.mo.ni"),
        purpose_code="bg", file_type_code="img",
        original_filename=f"{serial}.webp", stored_filename=f"{asset_id}.webp",
        mime_type="image/webp", extension=".webp", size_bytes=12,
        sha256="a" * 64, uploaded_at=STAMP, upload_date_local=date(2026, 12, 29),
        repository_path=f"assets/{serial}.webp", preview_path=None,
        status=status, operation_id=f"upload-{serial}", created_at=STAMP, updated_at=STAMP,
        duplicate=DuplicateMetadata(), dependencies=tuple(dependencies),
    )


def test_blocking_dependency_requires_a_resolved_local_asset():
    source = make_record("0001", dependencies=[
        DependencyReference("blocking", "ts-th.fu.mo.ni-bg-img-2912.0002")
    ])
    with pytest.raises(MissingBlockingDependencyError, match="does not resolve"):
        DependencyGraph([source])


def test_active_or_trash_dependent_blocks_every_lifecycle_transition():
    target = make_record("0001")
    active_dependent = make_record("0002", dependencies=[
        DependencyReference("blocking", target.asset_id)
    ])
    with pytest.raises(BlockingDependencyError, match="active/trash dependents"):
        DependencyGraph([target, active_dependent]).assert_transition_allowed(target.asset_id)

    trashed_dependent = make_record(
        "0002", status=AssetStatus.TRASH,
        dependencies=[DependencyReference("blocking", target.asset_id)],
    )
    with pytest.raises(BlockingDependencyError):
        DependencyGraph([target, trashed_dependent]).assert_transition_allowed(target.asset_id)


def test_permanently_deleted_dependents_do_not_block():
    target = make_record("0001")
    deleted_dependent = make_record(
        "0002", status=AssetStatus.PERMANENTLY_DELETED,
        dependencies=[DependencyReference("blocking", target.asset_id)],
    )
    DependencyGraph([target, deleted_dependent]).assert_transition_allowed(target.asset_id)


def test_blocking_cycle_blocks_its_entire_connected_component():
    first = make_record("0001", dependencies=[
        DependencyReference("blocking", "ts-th.fu.mo.ni-bg-img-2912.0002")
    ])
    second = make_record("0002", dependencies=[
        DependencyReference("blocking", first.asset_id)
    ])
    connected = make_record("0003", dependencies=[
        DependencyReference("blocking", first.asset_id)
    ])
    graph = DependencyGraph([first, second, connected])
    for item in (first, second, connected):
        with pytest.raises(DependencyCycleError, match="cycle affects"):
            graph.assert_transition_allowed(item.asset_id)


def test_informational_and_external_references_do_not_create_blocking_edges():
    target = make_record("0001")
    informational = make_record("0002", dependencies=[
        DependencyReference("informational", "scene-01")
    ])
    external = make_record("0003", dependencies=[
        DependencyReference("external", "remote-project-asset-01")
    ])
    DependencyGraph([target, informational, external]).assert_transition_allowed(target.asset_id)


def test_graph_rejects_mixed_project_snapshots():
    first = make_record("0001")
    second = make_record("0002")
    from dataclasses import replace
    second = replace(second, project_id="other-project")
    with pytest.raises(DependencyGraphError, match="mix project"):
        DependencyGraph([first, second])


def test_graph_rejects_stale_target_record():
    record = make_record("0001")
    graph = DependencyGraph([record])
    from dataclasses import replace
    newer = replace(record, revision=2)
    with pytest.raises(DependencyGraphError, match="stale"):
        graph.assert_transition_allowed(record.asset_id, expected_record=newer)
