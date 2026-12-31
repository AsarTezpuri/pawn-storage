from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading

import pytest

from pawn_storage.quota_admission import (
    MissingUsageSnapshotError, MeasuredUsageSnapshot, QuotaAdmissionConflictError,
    QuotaAdmissionService, QuotaExceededError, StaleUsageSnapshotError,
    QuotaOperationAlreadyResolvedError,
)
from pawn_storage.quota_persistence import (
    QuotaLedgerConflictError, QuotaLedgerRemoteError,
)
from pawn_storage.quota_reservations import QuotaReservationLedger, QuotaReservationStatus
from pawn_storage.mutation_queue import ProjectMutationQueue
from pawn_storage.quota import QuotaPolicy


NOW = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)


class Guard:
    def __init__(self):
        self.entered = 0
    def __enter__(self):
        self.entered += 1
        return self
    def __exit__(self, exc_type, exc, tb):
        return False


class MemoryStore:
    project_id = "project-a"
    def __init__(self):
        self.ledger = None
        self.sha = "sha-0"
        self.calls = 0
        self.failure = None
    def load(self):
        return None if self.ledger is None else type("Stored", (), {"ledger": self.ledger, "blob_sha": self.sha})()
    def create(self, ledger, *, message):
        if self.ledger is not None:
            from pawn_storage.quota_persistence import QuotaLedgerAlreadyExistsError
            raise QuotaLedgerAlreadyExistsError("exists")
        self.ledger = ledger
        self.sha = "sha-1"
        return self.sha
    def update(self, ledger, *, expected_sha, message):
        self.calls += 1
        if self.failure == "ambiguous":
            self.ledger = ledger
            self.sha = f"sha-{self.calls}"
            self.failure = None
            raise QuotaLedgerRemoteError("response lost")
        if self.failure == "conflict":
            self.failure = None
            self.ledger = QuotaReservationLedger(self.project_id)
            self.sha = "foreign-sha"
            raise QuotaLedgerConflictError("stale")
        if expected_sha != self.sha:
            raise QuotaLedgerConflictError("stale")
        self.ledger = ledger
        self.sha = f"sha-{self.calls + 1}"
        return self.sha


def snapshot(active=0, trash=0, previews=0, *, verified_at=NOW, ref="commit:abc"):
    return MeasuredUsageSnapshot(active, trash, previews, ref, verified_at)


def service(store=None, guard=None, **kwargs):
    selected = store or MemoryStore()
    queue = guard or Guard()
    return QuotaAdmissionService(selected, mutation_guard=queue, **kwargs), selected, queue


def test_snapshot_validates_totals_and_source_metadata():
    with pytest.raises(ValueError):
        snapshot(active=True)
    with pytest.raises(ValueError):
        snapshot(trash=1.2)
    with pytest.raises(ValueError):
        MeasuredUsageSnapshot(0, 0, 0, "", NOW)
    with pytest.raises(ValueError):
        MeasuredUsageSnapshot(0, 0, 0, "abc", datetime(2026, 12, 29))


def test_missing_stale_and_future_snapshots_are_rejected_before_mutation():
    app, store, guard = service()
    with pytest.raises(MissingUsageSnapshotError):
        app.admit("op", 1, snapshot=None, now=NOW)
    with pytest.raises(StaleUsageSnapshotError):
        app.admit("op", 1, snapshot=snapshot(verified_at=NOW - timedelta(minutes=6)), now=NOW)
    with pytest.raises(StaleUsageSnapshotError):
        app.admit("op", 1, snapshot=snapshot(verified_at=NOW + timedelta(seconds=1)), now=NOW)
    assert store.ledger is None and guard.entered == 0


def test_all_inventory_components_and_ledger_reservations_are_counted():
    app, store, _ = service()
    ledger, _ = QuotaReservationLedger("project-a").reserve("other-op", 50, created_at=NOW)
    store.ledger = ledger
    result = app.admit("new-op", 100, snapshot=snapshot(100, 200, 300), now=NOW)
    assert result.measured_bytes == 600
    assert result.outstanding_reserved_bytes == 150
    assert result.effective_usage_bytes == 650
    assert result.projected_usage_bytes == 750
    assert result.ledger.reserved_bytes == 150


def test_hard_limit_accepts_exact_boundary_and_rejects_one_byte_over():
    app, _, _ = service()
    exact = app.admit("exact", 100_000_000, snapshot=snapshot(active=700_000_000), now=NOW)
    assert exact.projected_usage_bytes == 800_000_000
    app2, store2, _ = service()
    with pytest.raises(QuotaExceededError) as error:
        app2.admit("over", 100_000_001, snapshot=snapshot(active=700_000_000), now=NOW)
    assert error.value.projected_bytes == 800_000_001
    assert store2.ledger is None


@pytest.mark.parametrize("usage,expected", [
    (699_999_999, "normal"), (700_000_000, "warning"),
    (749_999_999, "warning"), (750_000_000, "critical"),
    (799_999_999, "critical"), (800_000_000, "full"),
])
def test_warning_thresholds_are_reported_in_integer_bytes(usage, expected):
    app, _, _ = service()
    result = app.admit(f"op-{usage}", 0, snapshot=snapshot(active=usage), now=NOW)
    assert result.quota_status == expected


def test_existing_operation_is_idempotent_and_not_double_counted():
    app, store, _ = service()
    first = app.admit("same-op", 125, snapshot=snapshot(active=200), now=NOW)
    second = app.admit("same-op", 125, snapshot=snapshot(active=200), now=NOW)
    assert first.reservation == second.reservation
    assert second.already_reserved is True
    assert second.outstanding_reserved_bytes == 125
    assert second.effective_usage_bytes == 325
    assert second.projected_usage_bytes == 325
    assert store.ledger.reserved_bytes == 125
    with pytest.raises(ValueError):
        app.admit("same-op", 126, snapshot=snapshot(active=200), now=NOW)


def test_resolved_operation_id_cannot_be_reused():
    app, store, _ = service()
    first = app.admit("op", 10, snapshot=snapshot(), now=NOW)
    store.ledger = first.ledger.resolve(
        "op", outcome=QuotaReservationStatus.RELEASED, resolved_at=NOW + timedelta(seconds=1),
        evidence="confirmed absent",
    )
    with pytest.raises(QuotaOperationAlreadyResolvedError):
        app.admit("op", 10, snapshot=snapshot(), now=NOW)


def test_ambiguous_write_is_reconciled_without_duplicate_reservation():
    app, store, _ = service()
    app.admit("seed", 10, snapshot=snapshot(), now=NOW)
    store.failure = "ambiguous"
    result = app.admit("uncertain", 20, snapshot=snapshot(), now=NOW)
    assert result.already_reserved is True
    assert [item.operation_id for item in store.ledger.reservations] == ["seed", "uncertain"]


def test_conflict_reloads_and_retries_with_latest_ledger():
    app, store, _ = service()
    app.admit("seed", 10, snapshot=snapshot(), now=NOW)
    store.failure = "conflict"
    result = app.admit("after-conflict", 20, snapshot=snapshot(), now=NOW)
    assert result.reservation.operation_id == "after-conflict"
    assert store.ledger.reserved_bytes == 20


class ReusableProjectQueueGuard:
    def __init__(self, queue, project_id):
        self.queue = queue
        self.project_id = project_id
        self.local = threading.local()

    def __enter__(self):
        lease = self.queue.hold(self.project_id)
        lease.__enter__()
        stack = getattr(self.local, "leases", [])
        stack.append(lease)
        self.local.leases = stack
        return lease

    def __exit__(self, exc_type, exc, tb):
        lease = self.local.leases.pop()
        return lease.__exit__(exc_type, exc, tb)


def test_concurrent_quota_admissions_serialize_and_preserve_exact_hard_limit():
    store = MemoryStore()
    queue = ProjectMutationQueue()
    guard = ReusableProjectQueueGuard(queue, "project-a")
    app = QuotaAdmissionService(
        store,
        mutation_guard=guard,
        policy=QuotaPolicy(200, (175, 190)),
    )
    measured = snapshot(active=80)
    start = threading.Barrier(3)
    results = []
    errors = []

    def reserve(operation_id):
        start.wait(timeout=5)
        try:
            results.append(app.admit(operation_id, 60, snapshot=measured, now=NOW))
        except Exception as exc:
            errors.append(exc)

    workers = [
        threading.Thread(target=reserve, args=("concurrent-upload-a",)),
        threading.Thread(target=reserve, args=("concurrent-upload-b",)),
    ]
    for worker in workers:
        worker.start()
    start.wait(timeout=5)
    for worker in workers:
        worker.join(timeout=10)

    assert all(not worker.is_alive() for worker in workers)
    assert errors == []
    assert sorted(result.projected_usage_bytes for result in results) == [140, 200]
    assert store.ledger is not None
    assert store.ledger.reserved_bytes == 120
    assert {
        item.operation_id for item in store.ledger.reservations
    } == {"concurrent-upload-a", "concurrent-upload-b"}


def test_retry_exhaustion_is_typed_and_queue_guard_is_used():
    app, store, guard = service(max_attempts=1)
    app.admit("seed", 1, snapshot=snapshot(), now=NOW)
    store.failure = "conflict"
    with pytest.raises(QuotaAdmissionConflictError):
        app.admit("new", 1, snapshot=snapshot(), now=NOW)
    assert guard.entered == 2


def test_project_isolation_rejects_a_foreign_loaded_ledger():
    store = MemoryStore()
    store.ledger = QuotaReservationLedger("project-b")
    app, _, _ = service(store=store)
    with pytest.raises(ValueError, match="another project"):
        app.admit("op", 5, snapshot=snapshot(), now=NOW)


def test_invalid_requested_size_rejected_without_reservation():
    app, store, _ = service()
    for value in (True, 1.5, -1):
        with pytest.raises(ValueError):
            app.admit("op", value, snapshot=snapshot(), now=NOW)
    assert store.ledger is None


class RecordingBinaryStore:
    """Test-only byte store that records whether quota was reserved first."""
    def __init__(self, ledger_store):
        self.ledger_store = ledger_store
        self.objects = {}
        self.fail_after_commit = False

    def create(self, path, content):
        assert self.ledger_store.ledger is not None
        assert any(item.operation_id == "upload-integration-001"
                   for item in self.ledger_store.ledger.reservations)
        if path in self.objects:
            raise FileExistsError(path)
        self.objects[path] = bytes(content)
        if self.fail_after_commit:
            self.fail_after_commit = False
            raise TimeoutError("simulated response loss after object commit")
        return len(content)


def test_upload_flow_reserves_quota_before_binary_create_and_settles_after_verify():
    app, ledger_store, _ = service()
    binary = RecordingBinaryStore(ledger_store)
    payload = b"verified upload payload"
    admission = app.admit(
        "upload-integration-001", len(payload),
        snapshot=snapshot(active=100, trash=20, previews=5), now=NOW,
    )
    assert admission.projected_usage_bytes == 100 + 20 + 5 + len(payload)
    assert binary.create("assets/item.bin", payload) == len(payload)
    assert binary.objects["assets/item.bin"] == payload
    verified = ledger_store.ledger.resolve(
        "upload-integration-001", outcome=QuotaReservationStatus.COMMITTED,
        resolved_at=NOW + timedelta(seconds=1), evidence="sha256:verified-object",
    )
    ledger_store.ledger = verified
    assert ledger_store.ledger.reserved_bytes == 0


def test_ambiguous_binary_create_keeps_quota_reserved_until_reconciliation():
    app, ledger_store, _ = service()
    binary = RecordingBinaryStore(ledger_store)
    binary.fail_after_commit = True
    app.admit(
        "upload-integration-001", 7, snapshot=snapshot(active=100), now=NOW,
    )
    with pytest.raises(TimeoutError, match="response loss"):
        binary.create("assets/ambiguous.bin", b"payload")
    assert binary.objects["assets/ambiguous.bin"] == b"payload"
    ledger_store.ledger = ledger_store.ledger.mark_reconciliation_required(
        "upload-integration-001"
    )
    assert ledger_store.ledger.reserved_bytes == 7
    reconciled = ledger_store.ledger.resolve(
        "upload-integration-001", outcome=QuotaReservationStatus.COMMITTED,
        resolved_at=NOW + timedelta(seconds=1), evidence="remote-inspection:sha256-match",
    )
    assert reconciled.reserved_bytes == 0


def test_committed_uploads_after_snapshot_remain_counted_until_inventory_refresh():
    app, store, _ = service()
    first = app.admit("first-upload", 120, snapshot=snapshot(active=100), now=NOW)
    store.ledger = first.ledger.resolve(
        "first-upload", outcome=QuotaReservationStatus.COMMITTED,
        resolved_at=NOW + timedelta(seconds=1), evidence="verified registry and binary",
    )

    # The old snapshot predates the committed upload, so the new admission
    # must continue counting those 120 bytes even though they are no longer reserved.
    second = app.admit(
        "second-upload", 30,
        snapshot=snapshot(active=100, verified_at=NOW),
        now=NOW + timedelta(seconds=2),
    )
    assert second.outstanding_reserved_bytes == 150
    assert second.effective_usage_bytes == 220
    assert second.projected_usage_bytes == 250

    # A verified inventory snapshot taken after the commit already includes it.
    refreshed = app.admit(
        "third-upload", 30,
        snapshot=snapshot(active=220, verified_at=NOW + timedelta(seconds=2)),
        now=NOW + timedelta(seconds=3),
    )
    assert refreshed.outstanding_reserved_bytes == 60
    assert refreshed.effective_usage_bytes == 250
    assert refreshed.projected_usage_bytes == 280


def test_committed_bytes_equal_to_snapshot_timestamp_are_counted_conservatively():
    app, store, _ = service()
    first = app.admit("same-time-upload", 40, snapshot=snapshot(), now=NOW)
    store.ledger = first.ledger.resolve(
        "same-time-upload", outcome=QuotaReservationStatus.COMMITTED,
        resolved_at=NOW, evidence="verified",
    )
    result = app.admit("next", 1, snapshot=snapshot(verified_at=NOW), now=NOW)
    assert result.outstanding_reserved_bytes == 41
    assert result.effective_usage_bytes == 40
    assert result.projected_usage_bytes == 41


def test_ten_concurrent_quota_admissions_never_oversubscribe_hard_limit():
    class ThreadSafeGuard:
        def __init__(self):
            self.entered = 0
            self.lock = threading.Lock()

        def __enter__(self):
            self.lock.acquire()
            self.entered += 1
            return self

        def __exit__(self, exc_type, exc, tb):
            self.lock.release()
            return False

    workers = 10
    store = MemoryStore()
    guard = ThreadSafeGuard()
    app = QuotaAdmissionService(
        store,
        mutation_guard=guard,
        policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
    )
    measured = snapshot()
    start = threading.Barrier(workers)

    def reserve(index):
        start.wait(timeout=5)
        try:
            return app.admit(
                f"hard-limit-worker-{index}",
                100_000_000,
                snapshot=measured,
                now=NOW,
            )
        except QuotaExceededError:
            return None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(reserve, range(workers)))

    admitted = [result for result in results if result is not None]
    assert len(admitted) == 8
    assert store.ledger.reserved_bytes == 800_000_000
    assert len(store.ledger.reservations) == 8
    assert len({item.operation_id for item in store.ledger.reservations}) == 8
    assert guard.entered == workers



def test_hundred_concurrent_quota_admissions_respect_project_hard_limit():
    class ThreadSafeGuard:
        def __init__(self):
            self.entered = 0
            self.lock = threading.Lock()

        def __enter__(self):
            self.lock.acquire()
            self.entered += 1
            return self

        def __exit__(self, exc_type, exc, tb):
            self.lock.release()
            return False

    workers = 100
    bytes_each = 10_000_000
    store = MemoryStore()
    guard = ThreadSafeGuard()
    app = QuotaAdmissionService(
        store,
        mutation_guard=guard,
        policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
    )
    measured = snapshot()
    start = threading.Barrier(workers)

    def reserve(index):
        start.wait(timeout=15)
        try:
            return app.admit(
                f"stress-worker-{index}",
                bytes_each,
                snapshot=measured,
                now=NOW,
            )
        except QuotaExceededError:
            return None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(reserve, range(workers)))

    admitted = [result for result in results if result is not None]
    assert len(admitted) == 80
    assert store.ledger.reserved_bytes == 800_000_000
    assert len(store.ledger.reservations) == 80
    assert len({item.operation_id for item in store.ledger.reservations}) == 80
    assert guard.entered == workers



def test_inventory_snapshot_counts_metadata_archives_and_final_video_bytes():
    measured = MeasuredUsageSnapshot(
        100, 20, 30, "commit:complete-inventory", NOW,
        metadata_bytes=40, archive_bytes=50, final_video_bytes=60,
    )
    assert measured.measured_bytes == 300


@pytest.mark.parametrize("field", [
    "metadata_bytes", "archive_bytes", "final_video_bytes",
])
def test_additional_inventory_components_reject_invalid_byte_counts(field):
    values = dict(
        active_asset_bytes=0, trash_asset_bytes=0, preview_bytes=0,
        source_ref="commit:inventory", verified_at=NOW,
        metadata_bytes=0, archive_bytes=0, final_video_bytes=0,
    )
    values[field] = -1
    with pytest.raises(ValueError, match="non-negative integer"):
        MeasuredUsageSnapshot(**values)


def test_quota_admission_includes_archive_and_metadata_inventory_totals():
    app, _, _ = service()
    complete = MeasuredUsageSnapshot(
        100, 0, 0, "commit:complete", NOW,
        metadata_bytes=200, archive_bytes=300, final_video_bytes=400,
    )
    result = app.admit("complete-inventory-op", 100, snapshot=complete, now=NOW)
    assert result.measured_bytes == 1000
    assert result.projected_usage_bytes == 1100
