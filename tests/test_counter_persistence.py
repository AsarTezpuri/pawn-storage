import base64
from datetime import date, datetime, timezone

import pytest

from pawn_storage.counter_persistence import (
    CounterAlreadyExistsError,
    CounterConflictError,
    CounterContentError,
    CounterPermissionError,
    CounterRateLimitError,
    GitHubContentsAssetIdCounterStore,
    counter_state_path,
)
from pawn_storage.counters import AssetIdCounterScope, AssetIdCounterState
from pawn_storage.persistence import ContentsHTTPError


NOW = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)


def scope(upload_date=date(2026, 12, 29), story_code="th.fu.mo.ni"):
    return AssetIdCounterScope(
        project_id="talesmith",
        project_code="ts",
        story_code=story_code,
        purpose_code="bg",
        file_type_code="img",
        upload_date_local=upload_date,
    )


class FakeTransport:
    def __init__(self):
        self.files = {}
        self.calls = []
        self.failure = None

    def request(self, method, url, *, json=None):
        self.calls.append((method, url, json))
        if self.failure:
            raise self.failure
        key = url.split("?", 1)[0]
        if method == "GET":
            if key not in self.files:
                raise ContentsHTTPError(404, "missing")
            return self.files[key]
        if method == "PUT":
            existing = self.files.get(key)
            if existing and not json.get("sha"):
                raise ContentsHTTPError(422, "exists")
            if existing and json.get("sha") != existing["sha"]:
                raise ContentsHTTPError(409, "stale")
            if not existing and json.get("sha"):
                raise ContentsHTTPError(409, "missing")
            sha = f"blob-{len(self.files) + 1}"
            self.files[key] = {
                "content": json["content"],
                "encoding": "base64",
                "sha": sha,
            }
            return {"content": {"sha": sha}}
        raise AssertionError(method)


def store(transport):
    return GitHubContentsAssetIdCounterStore(
        owner="codistic-pawn",
        repository="TS-assets",
        branch="main",
        project_id="talesmith",
        project_code="ts",
        transport=transport,
    )


def test_scope_path_uses_full_local_date_and_separate_dimensions():
    first = scope(date(2026, 12, 29))
    next_year = scope(date(2027, 12, 29))
    other_story = scope(date(2026, 12, 29), "ot.he.rs")
    assert counter_state_path(first) == (
        "registry/state/counters/th.fu.mo.ni/bg-img-20261229.json"
    )
    assert counter_state_path(first) != counter_state_path(next_year)
    assert counter_state_path(first) != counter_state_path(other_story)


def test_reserve_is_monotonic_and_operation_idempotent():
    initial = AssetIdCounterState(scope())
    one, reservation = initial.reserve("operation-001", reserved_at=NOW)
    repeated, same = one.reserve("operation-001", reserved_at=NOW)
    two, next_reservation = repeated.reserve("operation-002", reserved_at=NOW)
    assert repeated is one
    assert same == reservation
    assert reservation.serial == 1
    assert reservation.asset_id == "ts-th.fu.mo.ni-bg-img-2912.0001"
    assert next_reservation.serial == 2
    assert two.next_serial == 3


def test_serial_is_not_truncated_after_four_digits():
    state = AssetIdCounterState(scope(), next_serial=10000)
    updated, reservation = state.reserve("operation-10000", reserved_at=NOW)
    assert reservation.serial == 10000
    assert reservation.asset_id.endswith(".10000")
    assert updated.next_serial == 10001


def test_shared_scope_uses_reserved_shared_story_code():
    shared = AssetIdCounterScope(
        project_id="talesmith", project_code="ts", story_code="sh",
        purpose_code="ob", file_type_code="img",
        upload_date_local=date(2026, 12, 29),
    )
    _, reservation = AssetIdCounterState(shared).reserve("shared-op", reserved_at=NOW)
    assert reservation.asset_id == "ts-sh-ob-img-2912.0001"


def test_counter_state_json_round_trip_and_strict_fields():
    state, _ = AssetIdCounterState(scope()).reserve("operation-001", reserved_at=NOW)
    decoded = AssetIdCounterState.from_json(state.to_json())
    assert decoded == state
    document = state.to_dict()
    document["unexpected"] = True
    with pytest.raises(ValueError):
        AssetIdCounterState.from_dict(document)


def test_counter_state_rejects_duplicate_operations_and_serials():
    state, first = AssetIdCounterState(scope()).reserve("operation-001", reserved_at=NOW)
    duplicate_operation = type(first)(
        scope=first.scope, operation_id=first.operation_id,
        serial=2, reserved_at=NOW,
    )
    with pytest.raises(ValueError):
        AssetIdCounterState(
            scope=state.scope, next_serial=3,
            reservations=(first, duplicate_operation),
        )
    duplicate_serial = type(first)(
        scope=first.scope, operation_id="operation-002",
        serial=first.serial, reserved_at=NOW,
    )
    with pytest.raises(ValueError):
        AssetIdCounterState(
            scope=state.scope, next_serial=2,
            reservations=(first, duplicate_serial),
        )


def test_store_create_load_and_sha_guarded_update():
    transport = FakeTransport()
    repo = store(transport)
    selected = scope()
    assert repo.load(selected) is None
    initial = AssetIdCounterState(selected)
    first_sha = repo.create(initial, message="create counter state")
    loaded = repo.load(selected)
    assert loaded.state == initial and loaded.blob_sha == first_sha

    updated, _ = initial.reserve("operation-001", reserved_at=NOW)
    second_sha = repo.update(
        updated, expected_sha=first_sha, message="reserve asset serial"
    )
    assert second_sha != first_sha
    assert transport.calls[-1][2]["sha"] == first_sha
    assert repo.load(selected).state == updated


def test_store_rejects_overwrite_and_stale_update():
    transport = FakeTransport()
    repo = store(transport)
    initial = AssetIdCounterState(scope())
    repo.create(initial, message="create")
    with pytest.raises(CounterAlreadyExistsError):
        repo.create(initial, message="overwrite")
    with pytest.raises(CounterConflictError):
        repo.update(initial, expected_sha="stale", message="stale update")


def test_store_rejects_malformed_remote_content():
    transport = FakeTransport()
    repo = store(transport)
    url = repo._url(scope())
    transport.files[url] = {
        "content": base64.b64encode(b"{bad").decode("ascii"),
        "encoding": "base64",
        "sha": "blob",
    }
    with pytest.raises(CounterContentError):
        repo.load(scope())


@pytest.mark.parametrize("status,error", [
    (401, CounterPermissionError),
    (403, CounterPermissionError),
    (429, CounterRateLimitError),
])
def test_store_maps_http_errors(status, error):
    transport = FakeTransport()
    transport.failure = ContentsHTTPError(status)
    with pytest.raises(error):
        store(transport).load(scope())


def test_store_enforces_project_isolation():
    transport = FakeTransport()
    repo = store(transport)
    foreign = AssetIdCounterScope(
        project_id="other-project", project_code="ot", story_code="th.fu.mo.ni",
        purpose_code="bg", file_type_code="img",
        upload_date_local=date(2026, 12, 29),
    )
    with pytest.raises(ValueError):
        repo.load(foreign)
