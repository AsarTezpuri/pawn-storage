from datetime import datetime, timezone
import hashlib

import pytest

from pawn_storage.binary_store import (
    BinaryObjectAlreadyExistsError, BinaryObjectNotFoundError, BinaryObjectRemoteError,
)
from pawn_storage.lifecycle_objects import LifecycleObjectExecutionError, LifecycleObjectExecutor
from test_github_binary_store import make_store


NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)


def test_move_copies_verifies_and_removes_source():
    store, _ = make_store()
    payload = b"lifecycle-original-bytes"
    digest = hashlib.sha256(payload).hexdigest()
    store.create("assets/source.webp", payload, message="upload")
    executor = LifecycleObjectExecutor(store)

    evidence = executor.move(
        role="original", source_path="assets/source.webp",
        destination_path="trash/assets/source.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )

    assert evidence.result == "present_verified"
    assert evidence.object_path == "trash/assets/source.webp"
    assert store.read("trash/assets/source.webp") == payload
    with pytest.raises(BinaryObjectNotFoundError):
        store.inspect("assets/source.webp")


def test_move_replay_reconciles_existing_destination_and_absent_source():
    store, _ = make_store()
    payload = b"retry-safe-bytes"
    digest = hashlib.sha256(payload).hexdigest()
    store.create("assets/source.webp", payload, message="upload")
    executor = LifecycleObjectExecutor(store)
    executor.move(
        role="original", source_path="assets/source.webp",
        destination_path="trash/assets/source.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )
    replay = executor.move(
        role="original", source_path="assets/source.webp",
        destination_path="trash/assets/source.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )
    assert replay.result == "present_verified"


def test_move_rejects_conflicting_destination_bytes():
    store, _ = make_store()
    payload = b"source"
    store.create("assets/source.webp", payload, message="upload")
    store.create("trash/assets/source.webp", b"different", message="other")
    executor = LifecycleObjectExecutor(store)
    with pytest.raises(LifecycleObjectExecutionError, match="does not match"):
        executor.move(
            role="original", source_path="assets/source.webp",
            destination_path="trash/assets/source.webp",
            expected_size=len(payload), expected_sha256=hashlib.sha256(payload).hexdigest(),
            operation_id="lifecycle-op-0001", at=NOW,
        )


def test_move_rejects_when_source_and_destination_are_both_missing():
    store, _ = make_store()
    executor = LifecycleObjectExecutor(store)
    with pytest.raises(LifecycleObjectExecutionError, match="neither source nor destination"):
        executor.move(
            role="original", source_path="assets/missing.webp",
            destination_path="trash/assets/missing.webp",
            expected_size=10, expected_sha256="a" * 64,
            operation_id="lifecycle-op-0001", at=NOW,
        )


def test_delete_returns_typed_role_bound_absence_proof():
    store, _ = make_store()
    payload = b"delete-me"
    digest = hashlib.sha256(payload).hexdigest()
    store.create("trash/assets/delete.webp", payload, message="upload")
    executor = LifecycleObjectExecutor(store)
    evidence, absence = executor.delete(
        role="preview", path="trash/assets/delete.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )
    assert evidence.result == "absent_verified"
    assert evidence.role == "preview"
    assert absence.role == "preview"
    assert absence.path == "trash/assets/delete.webp"
