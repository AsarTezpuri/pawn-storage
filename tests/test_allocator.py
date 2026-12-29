from datetime import date, datetime, timezone

import pytest

from pawn_storage.allocator import (
    AssetIdAllocationConflictError,
    AssetIdAllocator,
)
from pawn_storage.counter_persistence import (
    CounterAlreadyExistsError,
    CounterConflictError,
    CounterRemoteError,
    StoredAssetIdCounterState,
)
from pawn_storage.counters import AssetIdCounterScope, AssetIdCounterState


NOW = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)


def scope(project_id="talesmith", project_code="ts"):
    return AssetIdCounterScope(
        project_id=project_id,
        project_code=project_code,
        story_code="th.fu.mo.ni",
        purpose_code="bg",
        file_type_code="img",
        upload_date_local=date(2026, 12, 29),
    )


class FakeStore:
    def __init__(self):
        self.states = {}
        self.sha_number = 0
        self.mode = None
        self.mode_used = False

    def _save(self, state):
        self.sha_number += 1
        sha = f"blob-{self.sha_number}"
        self.states[state.scope] = StoredAssetIdCounterState(state, sha)
        return sha

    def load(self, selected_scope):
        return self.states.get(selected_scope)

    def create(self, state, *, message):
        if self.mode == "always_conflict":
            raise CounterConflictError("forced conflict")
        if state.scope in self.states:
            raise CounterAlreadyExistsError("exists")
        if self.mode == "create_conflict_once" and not self.mode_used:
            self.mode_used = True
            external, _ = AssetIdCounterState(state.scope).reserve(
                "external-operation", reserved_at=NOW
            )
            self._save(external)
            raise CounterAlreadyExistsError("another writer created state")
        if self.mode == "ambiguous_create_committed_once" and not self.mode_used:
            self.mode_used = True
            self._save(state)
            raise CounterRemoteError("response lost after commit")
        if self.mode == "ambiguous_create_not_committed_once" and not self.mode_used:
            self.mode_used = True
            raise CounterRemoteError("request outcome unknown")
        self._save(state)
        return self.states[state.scope].blob_sha

    def update(self, state, *, expected_sha, message):
        current = self.states.get(state.scope)
        if self.mode == "always_conflict":
            raise CounterConflictError("forced conflict")
        if current is None or current.blob_sha != expected_sha:
            raise CounterConflictError("stale sha")
        if self.mode == "stale_update_once" and not self.mode_used:
            self.mode_used = True
            external, _ = current.state.reserve(
                "external-operation", reserved_at=NOW
            )
            self._save(external)
            raise CounterConflictError("another writer updated state")
        if self.mode == "ambiguous_update_committed_once" and not self.mode_used:
            self.mode_used = True
            self._save(state)
            raise CounterRemoteError("response lost after commit")
        if self.mode == "ambiguous_update_not_committed_once" and not self.mode_used:
            self.mode_used = True
            raise CounterRemoteError("request outcome unknown")
        self._save(state)
        return self.states[state.scope].blob_sha


def allocator(store, attempts=3):
    return AssetIdAllocator(store, max_attempts=attempts)


def test_first_and_next_reservations_are_persisted():
    store = FakeStore()
    service = allocator(store)
    first = service.reserve(scope(), operation_id="op-1", reserved_at=NOW)
    second = service.reserve(scope(), operation_id="op-2", reserved_at=NOW)
    assert first.serial == 1
    assert second.serial == 2
    assert store.load(scope()).state.next_serial == 3


def test_repeated_operation_returns_original_reservation():
    store = FakeStore()
    service = allocator(store)
    first = service.reserve(scope(), operation_id="op-1", reserved_at=NOW)
    repeated = service.reserve(scope(), operation_id="op-1", reserved_at=NOW)
    assert repeated == first
    assert store.load(scope()).state.next_serial == 2


def test_create_race_reloads_and_allocates_next_serial():
    store = FakeStore()
    store.mode = "create_conflict_once"
    result = allocator(store).reserve(scope(), operation_id="op-target", reserved_at=NOW)
    assert result.serial == 2
    assert store.load(scope()).state.next_serial == 3


@pytest.mark.parametrize("mode", [
    "ambiguous_create_committed_once",
    "ambiguous_create_not_committed_once",
])
def test_ambiguous_create_is_reconciled_before_retry(mode):
    store = FakeStore()
    store.mode = mode
    result = allocator(store).reserve(scope(), operation_id="op-1", reserved_at=NOW)
    assert result.serial == 1
    assert store.load(scope()).state.reservations[0].operation_id == "op-1"


def test_stale_update_reloads_and_preserves_serial_uniqueness():
    store = FakeStore()
    initial = AssetIdCounterState(scope())
    store._save(initial)
    store.mode = "stale_update_once"
    result = allocator(store).reserve(scope(), operation_id="op-target", reserved_at=NOW)
    assert result.serial == 2
    assert [r.serial for r in store.load(scope()).state.reservations] == [1, 2]


@pytest.mark.parametrize("mode", [
    "ambiguous_update_committed_once",
    "ambiguous_update_not_committed_once",
])
def test_ambiguous_update_is_reconciled_before_retry(mode):
    store = FakeStore()
    store._save(AssetIdCounterState(scope()))
    store.mode = mode
    result = allocator(store).reserve(scope(), operation_id="op-1", reserved_at=NOW)
    assert result.serial == 1
    assert store.load(scope()).state.reservations[0].operation_id == "op-1"


def test_retry_exhaustion_is_typed():
    store = FakeStore()
    store.mode = "always_conflict"
    with pytest.raises(AssetIdAllocationConflictError):
        allocator(store, attempts=2).reserve(
            scope(), operation_id="op-1", reserved_at=NOW
        )


def test_project_scopes_are_isolated():
    store = FakeStore()
    service = allocator(store)
    first = service.reserve(scope(), operation_id="op-1", reserved_at=NOW)
    other_scope = scope("other-project", "ot")
    other = service.reserve(other_scope, operation_id="op-1", reserved_at=NOW)
    assert first.serial == other.serial == 1
    assert len(store.states) == 2
