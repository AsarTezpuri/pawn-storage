from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import threading

import pytest

from pawn_storage.mutation_queue import ProjectMutationQueue
from pawn_storage.production_admission import (
    ProductionEstimateRequiredError, ProductionOutputEstimate,
    ProductionPipelineAdmissionService, ProductionPipelineAlreadyReservedError,
    ProductionPipelineCompletion, ProductionPipelineReconciliationRequiredError,
)
from pawn_storage.quota_admission import (
    MeasuredUsageSnapshot, QuotaAdmissionService, QuotaExceededError,
)
from pawn_storage.quota_persistence import QuotaLedgerRemoteError
from pawn_storage.quota_reservations import QuotaReservationLedger, QuotaReservationStatus

NOW = datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)


class Guard:
    def __init__(self):
        self.entered = 0

    def __enter__(self):
        self.entered += 1
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class MemoryStore:
    project_id = "talesmith"

    def __init__(self):
        self.ledger = None
        self.sha = "sha-0"
        self.failure = None
        self.calls = 0

    def load(self):
        if self.ledger is None:
            return None
        return type("Stored", (), {"ledger": self.ledger, "blob_sha": self.sha})()

    def create(self, ledger, *, message):
        if self.ledger is not None:
            raise AssertionError("create called twice")
        self.ledger = ledger
        self.sha = "sha-1"
        return self.sha

    def update(self, ledger, *, expected_sha, message):
        self.calls += 1
        if expected_sha != self.sha:
            from pawn_storage.quota_persistence import QuotaLedgerConflictError
            raise QuotaLedgerConflictError("stale SHA")
        self.ledger = ledger
        self.sha = f"sha-{self.calls + 1}"
        if self.failure == "ambiguous":
            self.failure = None
            raise QuotaLedgerRemoteError("provider committed but acknowledgement was lost")
        return self.sha


def make_service(store=None):
    selected = store or MemoryStore()
    guard = Guard()
    admission = QuotaAdmissionService(selected, mutation_guard=guard)
    return ProductionPipelineAdmissionService(admission, clock=lambda: NOW), selected, guard


def snapshot(usage=100, *, verified_at=NOW):
    return MeasuredUsageSnapshot(usage, 0, 0, "inventory:commit-abc", verified_at)


def estimate(total=1_000_000):
    return ProductionOutputEstimate(
        asset_bytes=total // 2,
        preview_bytes=total // 10,
        metadata_bytes=total // 10,
        final_video_bytes=total - (total // 2) - (total // 10) - (total // 10),
    )


def completion(size=900_000):
    return ProductionPipelineCompletion(size, "verified-output:manifest-sha256-abc")


def test_pipeline_callback_runs_only_after_full_durable_reservation():
    service, store, _ = make_service()
    called = []

    def run(admission):
        called.append(admission)
        assert store.ledger.reserved_bytes == estimate().total_bytes
        assert store.ledger.reservations[0].status is QuotaReservationStatus.RESERVED
        return "rendered-mp4", completion()

    result = service.execute(
        "production-op-0001", estimate=estimate(), snapshot=snapshot(),
        now=NOW, run_pipeline=run,
    )
    assert called
    assert result.result == "rendered-mp4"
    assert result.completion.stored_bytes == 900_000
    reservation = store.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.COMMITTED
    assert reservation.resolution_evidence == "verified-output:manifest-sha256-abc"
    assert store.ledger.reserved_bytes == 0


def test_hard_quota_blocks_before_pipeline_callback():
    service, store, _ = make_service()
    called = []
    with pytest.raises(QuotaExceededError):
        service.execute(
            "production-op-0002", estimate=estimate(100),
            snapshot=snapshot(800_000_000), now=NOW,
            run_pipeline=lambda admission: called.append(admission),
        )
    assert called == []
    assert store.ledger is None


def test_insufficient_estimated_capacity_blocks_before_pipeline_callback():
    service, store, _ = make_service()
    called = []
    with pytest.raises(QuotaExceededError):
        service.execute(
            "production-op-0003", estimate=estimate(2_000),
            snapshot=snapshot(799_999_000), now=NOW,
            run_pipeline=lambda admission: called.append(admission),
        )
    assert called == []
    assert store.ledger is None


def test_missing_snapshot_or_estimate_fails_closed_before_reservation():
    service, store, _ = make_service()
    called = []
    with pytest.raises(ProductionEstimateRequiredError):
        service.execute(
            "production-op-0004", estimate=estimate(), snapshot=None,
            now=NOW, run_pipeline=lambda admission: called.append(admission),
        )
    with pytest.raises(ProductionEstimateRequiredError):
        service.execute(
            "production-op-0005", estimate=None, snapshot=snapshot(),
            now=NOW, run_pipeline=lambda admission: called.append(admission),
        )
    assert called == []
    assert store.ledger is None


def test_zero_or_incomplete_output_estimate_is_rejected():
    with pytest.raises(ProductionEstimateRequiredError):
        ProductionOutputEstimate(0, 0, 0, 0)
    with pytest.raises(ValueError):
        ProductionOutputEstimate(-1, 0, 0, 1)


def test_pipeline_exception_keeps_reservation_counted_for_reconciliation():
    service, store, _ = make_service()

    def fail(_admission):
        raise TimeoutError("render provider outcome unknown")

    with pytest.raises(ProductionPipelineReconciliationRequiredError):
        service.execute(
            "production-op-0006", estimate=estimate(), snapshot=snapshot(),
            now=NOW, run_pipeline=fail,
        )
    reservation = store.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert store.ledger.reserved_bytes == estimate().total_bytes


def test_output_overrun_keeps_reservation_counted_and_blocks_success():
    service, store, _ = make_service()
    with pytest.raises(ProductionPipelineReconciliationRequiredError, match="exceeded"):
        service.execute(
            "production-op-0007", estimate=estimate(100),
            snapshot=snapshot(), now=NOW,
            run_pipeline=lambda _admission: ("too-large", completion(101)),
        )
    assert store.ledger.reservations[0].status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert store.ledger.reserved_bytes == 100


def test_existing_unresolved_reservation_never_restarts_pipeline_automatically():
    service, store, _ = make_service()
    service.quota_admission.admit(
        "production-op-0008", estimate().total_bytes,
        snapshot=snapshot(), now=NOW,
    )
    called = []
    with pytest.raises(ProductionPipelineAlreadyReservedError):
        service.execute(
            "production-op-0008", estimate=estimate(), snapshot=snapshot(),
            now=NOW, run_pipeline=lambda admission: called.append(admission),
        )
    assert called == []
    assert store.ledger.reserved_bytes == estimate().total_bytes


def test_lost_commit_acknowledgement_is_reconciled_by_durable_readback():
    store = MemoryStore()
    service, _, _ = make_service(store)
    store.failure = "ambiguous"
    result = service.execute(
        "production-op-0009", estimate=estimate(), snapshot=snapshot(),
        now=NOW,
        run_pipeline=lambda _admission: ("complete", completion()),
    )
    assert result.result == "complete"
    assert store.ledger.reservations[0].status is QuotaReservationStatus.COMMITTED



def test_concurrent_production_runs_reserve_before_callbacks_without_overbooking():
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

    workers = 20
    store = MemoryStore()
    guard = ThreadSafeGuard()
    quota = QuotaAdmissionService(store, mutation_guard=guard)
    service = ProductionPipelineAdmissionService(quota, clock=lambda: NOW)
    measured = snapshot(700_000_000)
    start = threading.Barrier(workers)
    callbacks = []
    callback_lock = threading.Lock()

    def run(index):
        start.wait(timeout=5)

        def pipeline(admission):
            with callback_lock:
                callbacks.append(admission.reservation.operation_id)
            return (
                f"mp4-{index}",
                ProductionPipelineCompletion(9_000_000, f"verified-output-{index}"),
            )

        try:
            return service.execute(
                f"prod-pipeline-{index:04d}",
                estimate=estimate(10_000_000),
                snapshot=measured,
                now=NOW,
                run_pipeline=pipeline,
            )
        except QuotaExceededError:
            return None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(run, range(workers)))

    admitted = [item for item in results if item is not None]
    committed_bytes = sum(
        item.size_bytes for item in store.ledger.reservations
        if item.status is QuotaReservationStatus.COMMITTED
    )
    assert len(admitted) == 10
    assert len(callbacks) == 10
    assert len(store.ledger.reservations) == 10
    assert committed_bytes == 100_000_000
    assert store.ledger.reserved_bytes == 0
    assert guard.entered >= workers
