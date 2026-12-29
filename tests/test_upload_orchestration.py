import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from pawn_storage.binary_store import (
    BinaryObjectEvidence, BinaryObjectNotFoundError, BinaryObjectRemoteError,
)
from pawn_storage.quota_admission import (
    MeasuredUsageSnapshot, QuotaAdmissionService,
)
from pawn_storage.quota_persistence import StoredQuotaReservationLedger
from pawn_storage.quota_reservations import QuotaReservationStatus
from pawn_storage.upload_orchestration import (
    QuotaAwareBinaryUploadService, UploadReconciliationRequiredError,
)

STAMP = datetime(2026, 12, 29, 5, tzinfo=timezone.utc)


class Guard:
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        return False


class MemoryQuotaStore:
    project_id = "talesmith"
    def __init__(self):
        self.stored = None
        self.revision = 0
    def load(self):
        return self.stored
    def create(self, ledger, *, message):
        assert self.stored is None
        self.revision += 1
        self.stored = StoredQuotaReservationLedger(ledger, f"blob-{self.revision}")
        return self.stored.blob_sha
    def update(self, ledger, *, expected_sha, message):
        if self.stored is None or self.stored.blob_sha != expected_sha:
            raise AssertionError("stale quota ledger update")
        self.revision += 1
        self.stored = StoredQuotaReservationLedger(ledger, f"blob-{self.revision}")
        return self.stored.blob_sha


class MemoryBinaryStore:
    def __init__(self):
        self.objects = {}
        self.fail_after_create = False
        self.fail_inspect = False
        self.absent_after_failure = False
    def create(self, path, content, *, message):
        if path in self.objects:
            raise ValueError("already exists")
        self.objects[path] = bytes(content)
        if self.fail_after_create:
            self.fail_after_create = False
            raise BinaryObjectRemoteError("response lost after remote commit")
        return self.inspect(path)
    def inspect(self, path):
        if self.fail_inspect:
            raise BinaryObjectRemoteError("remote inspection unavailable")
        if path not in self.objects or self.absent_after_failure:
            raise BinaryObjectNotFoundError("not found")
        content = self.objects[path]
        return BinaryObjectEvidence(
            path, len(content), hashlib.sha256(content).hexdigest(),
            hashlib.sha1(b"blob " + str(len(content)).encode() + bytes([0]) + content).hexdigest(),
        )


def make_service():
    quota_store = MemoryQuotaStore()
    binary = MemoryBinaryStore()
    times = iter((STAMP, STAMP + timedelta(seconds=1), STAMP + timedelta(seconds=2)))
    admission = QuotaAdmissionService(quota_store, mutation_guard=Guard())
    service = QuotaAwareBinaryUploadService(
        admission, binary, clock=lambda: next(times),
    )
    snapshot = MeasuredUsageSnapshot(100, 20, 5, "inventory-commit-001", STAMP)
    return service, quota_store, binary, snapshot


def test_upload_reserves_quota_then_verifies_and_commits_reservation():
    service, ledger_store, binary, snapshot = make_service()
    receipt = service.upload(
        "upload-operation-001", "assets/item.bin", b"verified bytes",
        snapshot=snapshot, message="upload item",
    )
    assert receipt.evidence.sha256 == hashlib.sha256(b"verified bytes").hexdigest()
    assert receipt.recovered_after_ambiguous_response is False
    assert ledger_store.stored.ledger.reserved_bytes == 0
    assert ledger_store.stored.ledger.reservations[0].status is QuotaReservationStatus.COMMITTED


def test_timeout_after_remote_commit_is_inspected_and_settled_without_reupload():
    service, ledger_store, binary, snapshot = make_service()
    binary.fail_after_create = True
    receipt = service.upload(
        "upload-operation-002", "assets/ambiguous.bin", b"committed bytes",
        snapshot=snapshot, message="upload ambiguous item",
    )
    assert receipt.recovered_after_ambiguous_response is True
    assert receipt.evidence.sha256 == hashlib.sha256(b"committed bytes").hexdigest()
    assert ledger_store.stored.ledger.reserved_bytes == 0
    assert ledger_store.stored.ledger.reservations[0].status is QuotaReservationStatus.COMMITTED


def test_unavailable_remote_inspection_keeps_quota_reserved_for_reconciliation():
    service, ledger_store, binary, snapshot = make_service()
    binary.fail_after_create = True
    binary.fail_inspect = True
    with pytest.raises(UploadReconciliationRequiredError, match="quota remains reserved"):
        service.upload(
            "upload-operation-003", "assets/unknown.bin", b"unknown outcome",
            snapshot=snapshot, message="upload uncertain item",
        )
    reservation = ledger_store.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert ledger_store.stored.ledger.reserved_bytes == len(b"unknown outcome")


def test_confirmed_absence_releases_reservation_after_ambiguous_upload():
    service, ledger_store, binary, snapshot = make_service()
    binary.fail_after_create = True
    binary.absent_after_failure = True
    with pytest.raises(BinaryObjectRemoteError, match="response lost"):
        service.upload(
            "upload-operation-004", "assets/absent.bin", b"not committed",
            snapshot=snapshot, message="upload absent item",
        )
    reservation = ledger_store.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RELEASED
    assert ledger_store.stored.ledger.reserved_bytes == 0
