from datetime import datetime, timedelta, timezone
import hashlib
import threading

import pytest

from pawn_storage.allocator import AssetIdAllocator
from pawn_storage.binary_store import (
    BinaryObjectEvidence, BinaryObjectNotFoundError, BinaryObjectRemoteError,
)
from pawn_storage.counter_persistence import StoredAssetIdCounterState
from pawn_storage.counters import AssetIdCounterState
from pawn_storage.project import ProjectRegistration, ProjectStatus
from pawn_storage.mutation_queue import ProjectMutationQueue
from pawn_storage.quota import QuotaPolicy
from pawn_storage.quota_admission import (
    MeasuredUsageSnapshot, QuotaAdmissionService, QuotaExceededError,
)
from pawn_storage.quota_persistence import StoredQuotaReservationLedger
from pawn_storage.quota_reservations import QuotaReservationStatus
from pawn_storage.registry import AssetRecord, AssetScope
from pawn_storage.upload_pipeline import (
    AssetUploadCoordinator, AssetUploadProjectError,
    AssetUploadReconciliationRequiredError,
)

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)


class Guard:
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        return False


class MemoryQuotaStore:
    owner = "TasavvurSmith"
    repository = "ResourceMason-TS"
    branch = "main"
    project_id = "talesmith"
    path = "registry/state/quota-reservations.json"
    def __init__(self):
        self.stored = None
        self.version = 0
        self.fail_before_update = False
        self.fail_after_update = False
        self.fail_load_once = False
    def load(self):
        if self.fail_load_once:
            self.fail_load_once = False
            raise RuntimeError("quota ledger read-back unavailable")
        return self.stored
    def create(self, ledger, *, message):
        assert self.stored is None
        return self._save(ledger)
    def update(self, ledger, *, expected_sha, message):
        if self.stored is None or self.stored.blob_sha != expected_sha:
            raise AssertionError("stale quota ledger update")
        if self.fail_before_update:
            self.fail_before_update = False
            raise RuntimeError("quota settlement failed before commit")
        result = self._save(ledger)
        if self.fail_after_update:
            self.fail_after_update = False
            raise RuntimeError("quota settlement acknowledgement lost")
        return result
    def _save(self, ledger):
        self.version += 1
        self.stored = StoredQuotaReservationLedger(ledger, f"quota-{self.version}")
        return self.stored.blob_sha


class MemoryCounterStore:
    owner = "TasavvurSmith"
    path_root = "registry/state/counters"
    repository = "ResourceMason-TS"
    branch = "main"
    project_id = "talesmith"
    project_code = "ts"
    def __init__(self):
        self.states = {}
        self.version = 0
    def load(self, scope):
        return self.states.get(scope)
    def create(self, state, *, message):
        if state.scope in self.states:
            raise AssertionError("counter already exists")
        return self._save(state)
    def update(self, state, *, expected_sha, message):
        current = self.states.get(state.scope)
        if current is None or current.blob_sha != expected_sha:
            raise AssertionError("stale counter state")
        return self._save(state)
    def _save(self, state):
        self.version += 1
        stored = StoredAssetIdCounterState(state, f"counter-{self.version}")
        self.states[state.scope] = stored
        return stored.blob_sha


class MemoryBinaryStore:
    owner = "TasavvurSmith"
    repository = "ResourceMason-TS"
    branch = "main"
    def __init__(self):
        self.objects = {}
        self.fail_after_create_path = None
        self.fail_before_create_path = None
        self.fail_inspect_path_once = None
        self.wrong_sha_path = None
        self.calls = []
    def create(self, path, content, *, message):
        self.calls.append(("create", path))
        if path == self.fail_before_create_path:
            raise BinaryObjectRemoteError("simulated ambiguous create failure")
        if path in self.objects:
            raise BinaryObjectRemoteError("path already exists")
        self.objects[path] = bytes(content)
        if path == self.fail_after_create_path:
            raise BinaryObjectRemoteError("response lost after provider commit")
        return self.inspect(path)
    def inspect(self, path):
        self.calls.append(("inspect", path))
        if path == self.fail_inspect_path_once:
            self.fail_inspect_path_once = None
            raise BinaryObjectRemoteError("simulated provider read-back outage")
        if path not in self.objects:
            raise BinaryObjectNotFoundError(path)
        content = self.objects[path]
        sha256 = hashlib.sha256(content).hexdigest()
        if path == self.wrong_sha_path:
            sha256 = "0" * 64
        return BinaryObjectEvidence(
            path, len(content), sha256,
            hashlib.sha1(b"blob " + str(len(content)).encode() + bytes([0]) + content).hexdigest(),
        )


class MemoryRecordStore:
    owner = "TasavvurSmith"
    repository = "ResourceMason-TS"
    branch = "main"
    path = "registry/assets/record.json"
    def __init__(self):
        self.record = None
        self.blob_sha = None
        self.fail_after_create = False
        self.fail_before_create = False
        self.fail_load_once = False
        self.after_create = None
        self.loads = 0
    def load(self):
        self.loads += 1
        if self.fail_load_once:
            self.fail_load_once = False
            raise RuntimeError("registry read-back unavailable")
        if self.record is None:
            return None
        from types import SimpleNamespace
        return SimpleNamespace(record=self.record, blob_sha=self.blob_sha)
    def create(self, record, *, message):
        if self.fail_before_create:
            raise RuntimeError("registry create failed before commit")
        if self.record is not None:
            raise RuntimeError("record already exists")
        self.record = record
        self.blob_sha = "record-blob-1"
        if self.after_create is not None:
            self.after_create()
        if self.fail_after_create:
            raise RuntimeError("registry acknowledgement lost")
        return self.blob_sha


def make_registration(limit=800_000_000, status=ProjectStatus.ACTIVE):
    return ProjectRegistration(
        project_id="talesmith", project_code="ts",
        repository_owner="TasavvurSmith", repository_name="ResourceMason-TS",
        default_branch="main",
        required_paths=("assets", "previews", "registry"),
        quota_policy=QuotaPolicy(limit, (int(limit * 0.875), int(limit * 0.9375))),
        timezone="Asia/Kolkata",
        allowed_purpose_codes=("bg", "ch"),
        allowed_file_type_codes=("img", "vid"),
        status=status, created_at=NOW, updated_at=NOW,
    )


def make_coordinator(*, limit=800_000_000, registration=None, mutation_guard=None, record_store_resolver=None, counter_store=None):
    registration = registration or make_registration(limit=limit)
    quota_store = MemoryQuotaStore()
    counter_store = counter_store or MemoryCounterStore()
    binary = MemoryBinaryStore()
    record_store = MemoryRecordStore()
    admission = QuotaAdmissionService(
        quota_store, mutation_guard=mutation_guard or Guard(), policy=registration.quota_policy,
    )
    coordinator = AssetUploadCoordinator(
        registration=registration,
        allocator=AssetIdAllocator(counter_store),
        quota_admission=admission,
        binary_store=binary,
        record_store_resolver=record_store_resolver or (lambda asset_id: record_store),
        binary_path_resolver=lambda asset_id, role: (
            f"assets/{asset_id}.bin" if role == "original"
            else f"previews/{asset_id}.jpg"
        ),
        clock=lambda: NOW,
    )
    snapshot = MeasuredUsageSnapshot(100, 50, 25, "inventory-commit-1", NOW)
    return coordinator, quota_store, counter_store, binary, record_store, snapshot


def upload(coordinator, snapshot, *, preview=b"preview"):
    return coordinator.upload(
        "upload-op-001",
        scope=AssetScope("story", "th.fu.mo.ni"),
        purpose_code="bg", file_type_code="img",
        original_filename="scene.webp", stored_filename="scene.bin",
        mime_type="image/webp", extension=".webp",
        original_content=b"original", preview_content=preview,
        snapshot=snapshot, message="upload scene",
    )


def test_end_to_end_upload_reserves_combined_size_and_commits_registry():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()

    receipt = upload(coordinator, snapshot)

    assert receipt.record.asset_id == "ts-th.fu.mo.ni-bg-img-2912.0001"
    assert receipt.record.status.value == "active"
    assert receipt.record.size_bytes == len(b"original")
    assert receipt.record.preview_size_bytes == len(b"preview")
    assert receipt.record.stored_filename == "scene__ts-th.fu.mo.ni-bg-img-2912.0001.bin"
    assert receipt.record.sha256 == hashlib.sha256(b"original").hexdigest()
    assert receipt.record.preview_sha256 == hashlib.sha256(b"preview").hexdigest()
    assert receipt.record_blob_sha == "record-blob-1"
    assert set(binary.objects) == {
        f"assets/{receipt.record.asset_id}.bin",
        f"previews/{receipt.record.asset_id}.jpg",
    }
    reservation = quota.stored.ledger.reservations[0]
    assert reservation.size_bytes == len(b"original") + len(b"preview")
    assert reservation.status is QuotaReservationStatus.COMMITTED
    assert quota.stored.ledger.reserved_bytes == 0
    assert records.record == receipt.record


def test_ambiguous_binary_acknowledgement_recovers_only_after_exact_hash_readback():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    binary.fail_after_create_path = "assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin"

    receipt = upload(coordinator, snapshot, preview=None)

    assert receipt.recovered_objects == ("original",)
    assert receipt.record.asset_id.endswith(".0001")
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.COMMITTED
    assert len([call for call in binary.calls if call == ("create", "assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin")]) == 1


def test_preview_create_acknowledgement_loss_recovers_from_exact_hash_readback():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    path = "previews/ts-th.fu.mo.ni-bg-img-2912.0001.jpg"
    binary.fail_after_create_path = path

    receipt = upload(coordinator, snapshot)

    assert receipt.recovered_objects == ("preview",)
    assert receipt.record.preview_path == path
    assert binary.objects["assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin"] == b"original"
    assert binary.objects[path] == b"preview"
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.COMMITTED
    assert quota.stored.ledger.reservations[0].size_bytes == len(b"original") + len(b"preview")
    assert records.record == receipt.record
    assert len([call for call in binary.calls if call == ("create", path)]) == 1


def test_provider_create_with_mismatched_hash_evidence_fails_closed_before_registry_commit():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    path = "assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin"
    binary.wrong_sha_path = path

    with pytest.raises(AssetUploadReconciliationRequiredError, match="partial outcome"):
        upload(coordinator, snapshot, preview=None)

    assert binary.objects[path] == b"original"
    assert records.record is None
    reservation = quota.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert reservation.size_bytes == len(b"original")


def test_first_binary_create_ambiguous_with_confirmed_absence_retains_quota_for_reconciliation():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    path = "assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin"
    binary.fail_before_create_path = path

    with pytest.raises(AssetUploadReconciliationRequiredError, match="partial outcome"):
        upload(coordinator, snapshot, preview=None)

    reservation = quota.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert reservation.size_bytes == len(b"original")
    assert binary.objects == {}
    assert ("create", path) in binary.calls
    assert ("inspect", path) in binary.calls
    assert records.record is None
    assert len(counters.states) == 1
    assert next(iter(counters.states.values())).state.next_serial == 2

    with pytest.raises(AssetUploadReconciliationRequiredError, match="unresolved quota reservation"):
        upload(coordinator, snapshot, preview=None)


def test_preview_failure_after_original_upload_keeps_full_quota_reserved_and_blocks_retry():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    binary.fail_before_create_path = "previews/ts-th.fu.mo.ni-bg-img-2912.0001.jpg"

    with pytest.raises(AssetUploadReconciliationRequiredError, match="partial outcome"):
        upload(coordinator, snapshot)

    reservation = quota.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert reservation.size_bytes == len(b"original") + len(b"preview")
    assert reservation.status in {
        QuotaReservationStatus.RESERVED, QuotaReservationStatus.RECONCILIATION_REQUIRED
    }
    assert f"assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin" in binary.objects
    assert records.record is None
    with pytest.raises(AssetUploadReconciliationRequiredError, match="unresolved quota reservation"):
        upload(coordinator, snapshot)


def test_registry_acknowledgement_loss_recovers_only_exact_record_readback():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    records.fail_after_create = True

    receipt = upload(coordinator, snapshot)

    assert records.record == receipt.record
    assert records.loads == 1
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.COMMITTED


def test_unconfirmed_registry_write_keeps_quota_reserved():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    records.fail_before_create = True

    with pytest.raises(AssetUploadReconciliationRequiredError, match="registry record was not confirmed"):
        upload(coordinator, snapshot)

    assert records.record is None
    assert len(binary.objects) == 2
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.RECONCILIATION_REQUIRED


def test_hard_quota_rejects_before_asset_id_or_binary_side_effects():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator(limit=180)

    with pytest.raises(QuotaExceededError):
        upload(coordinator, snapshot)

    assert counters.states == {}
    assert binary.objects == {}
    assert quota.stored is None


def test_disabled_project_and_unapproved_catalogue_codes_are_rejected_at_construction_or_request():
    with pytest.raises(AssetUploadProjectError, match="not active"):
        make_coordinator(registration=make_registration(status=ProjectStatus.SUSPENDED))

    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    with pytest.raises(AssetUploadProjectError, match="not enabled"):
        coordinator.upload(
            "upload-op-invalid", scope=AssetScope("story", "th.fu.mo.ni"),
            purpose_code="zz", file_type_code="img",
            original_filename="scene.webp", stored_filename="scene.bin",
            mime_type="image/webp", extension=".webp",
            original_content=b"original", snapshot=snapshot, message="upload",
        )
    assert quota.stored is None
    assert counters.states == {}
    assert binary.objects == {}


def test_project_registration_and_quota_store_must_match():
    registration = make_registration()
    quota_store = MemoryQuotaStore()
    quota_store.project_id = "other-project"
    admission = QuotaAdmissionService(quota_store, mutation_guard=Guard(), policy=registration.quota_policy)
    with pytest.raises(AssetUploadProjectError, match="another project"):
        AssetUploadCoordinator(
            registration=registration, allocator=AssetIdAllocator(MemoryCounterStore()),
            quota_admission=admission, binary_store=MemoryBinaryStore(),
            record_store_resolver=lambda asset_id: MemoryRecordStore(),
            binary_path_resolver=lambda asset_id, role: f"assets/{asset_id}.{role}",
            clock=lambda: NOW,
        )


def test_quota_ledger_repository_must_match_project_registration():
    registration = make_registration()
    quota_store = MemoryQuotaStore()
    quota_store.repository = "wrong-assets-repo"
    admission = QuotaAdmissionService(
        quota_store, mutation_guard=Guard(), policy=registration.quota_policy,
    )
    with pytest.raises(AssetUploadProjectError, match="quota ledger store repository"):
        AssetUploadCoordinator(
            registration=registration,
            allocator=AssetIdAllocator(MemoryCounterStore()),
            quota_admission=admission,
            binary_store=MemoryBinaryStore(),
            record_store_resolver=lambda asset_id: MemoryRecordStore(),
            binary_path_resolver=lambda asset_id, role: f"assets/{asset_id}.{role}",
            clock=lambda: NOW,
        )


def test_quota_ledger_path_must_be_inside_registered_project_roots():
    registration = make_registration()
    quota_store = MemoryQuotaStore()
    quota_store.path = "unregistered/quota-reservations.json"
    admission = QuotaAdmissionService(
        quota_store, mutation_guard=Guard(), policy=registration.quota_policy,
    )
    with pytest.raises(AssetUploadProjectError, match="quota ledger path is outside"):
        AssetUploadCoordinator(
            registration=registration,
            allocator=AssetIdAllocator(MemoryCounterStore()),
            quota_admission=admission,
            binary_store=MemoryBinaryStore(),
            record_store_resolver=lambda asset_id: MemoryRecordStore(),
            binary_path_resolver=lambda asset_id, role: f"assets/{asset_id}.{role}",
            clock=lambda: NOW,
        )


def test_quota_ledger_store_without_path_is_rejected():
    registration = make_registration()
    quota_store = MemoryQuotaStore()
    quota_store.path = None
    admission = QuotaAdmissionService(
        quota_store, mutation_guard=Guard(), policy=registration.quota_policy,
    )
    with pytest.raises(AssetUploadProjectError, match="must expose its repository-relative path"):
        AssetUploadCoordinator(
            registration=registration,
            allocator=AssetIdAllocator(MemoryCounterStore()),
            quota_admission=admission,
            binary_store=MemoryBinaryStore(),
            record_store_resolver=lambda asset_id: MemoryRecordStore(),
            binary_path_resolver=lambda asset_id, role: f"assets/{asset_id}.{role}",
            clock=lambda: NOW,
        )


def test_asset_id_counter_requires_exact_registered_repository_binding():
    counter_store = MemoryCounterStore()
    counter_store.repository = None

    with pytest.raises(AssetUploadProjectError, match="Asset ID counter repository"):
        make_coordinator(counter_store=counter_store)


def test_asset_id_counter_path_root_must_be_registered():
    counter_store = MemoryCounterStore()
    counter_store.path_root = "unregistered/counters"

    with pytest.raises(AssetUploadProjectError, match="Asset ID counter path root is outside"):
        make_coordinator(counter_store=counter_store)


def test_upload_stores_and_paths_must_be_bound_to_registered_project():
    registration = make_registration()
    binary = MemoryBinaryStore()
    binary.repository = "wrong-assets-repo"
    quota_store = MemoryQuotaStore()
    admission = QuotaAdmissionService(
        quota_store, mutation_guard=Guard(), policy=registration.quota_policy,
    )
    with pytest.raises(AssetUploadProjectError, match="binary store repository"):
        AssetUploadCoordinator(
            registration=registration,
            allocator=AssetIdAllocator(MemoryCounterStore()),
            quota_admission=admission,
            binary_store=binary,
            record_store_resolver=lambda asset_id: MemoryRecordStore(),
            binary_path_resolver=lambda asset_id, role: f"assets/{asset_id}.{role}",
            clock=lambda: NOW,
        )


def test_unregistered_binary_path_is_rejected_before_any_binary_write():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    coordinator.binary_path_resolver = lambda asset_id, role: (
        f"unregistered/{asset_id}.bin"
    )
    with pytest.raises(AssetUploadProjectError, match="outside the project's registered"):
        upload(coordinator, snapshot)
    assert binary.objects == {}
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.RELEASED


def test_registry_path_outside_registered_roots_is_rejected_before_binary_write():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    records.path = "unregistered/records/record.json"

    with pytest.raises(AssetUploadProjectError, match="asset record path.*outside the project's registered"):
        upload(coordinator, snapshot)

    assert binary.objects == {}
    assert records.record is None
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.RELEASED


def test_registry_store_without_explicit_path_is_rejected_before_binary_write():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()

    class PathlessRecordStore:
        owner = "TasavvurSmith"
        repository = "ResourceMason-TS"
        branch = "main"

        def load(self):
            return None

        def create(self, record, *, message):
            raise AssertionError("registry write must not be reached")

    coordinator.record_store_resolver = lambda asset_id: PathlessRecordStore()

    with pytest.raises(AssetUploadProjectError, match="must expose its repository-relative path"):
        upload(coordinator, snapshot)

    assert binary.objects == {}
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.RELEASED


def test_invalid_registry_timestamp_is_rejected_before_binary_side_effects():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    with pytest.raises(ValueError, match="original_created_at must be a timezone-aware"):
        coordinator.upload(
            "upload-op-invalid-time",
            scope=AssetScope("story", "th.fu.mo.ni"),
            purpose_code="bg", file_type_code="img",
            original_filename="scene.webp", stored_filename="scene.bin",
            mime_type="image/webp", extension=".webp",
            original_content=b"original", snapshot=snapshot, message="upload",
            original_created_at=datetime(2026, 12, 28),
        )
    assert binary.objects == {}
    assert records.record is None
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.RELEASED


def test_binary_path_collision_with_different_bytes_is_not_accepted_as_recovery():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    path = "assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin"
    binary.objects[path] = b"foreign bytes"

    with pytest.raises(AssetUploadReconciliationRequiredError, match="partial outcome"):
        upload(coordinator, snapshot, preview=None)

    assert binary.objects[path] == b"foreign bytes"
    assert records.record is None
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert binary.calls.count(("create", path)) == 1
    assert binary.calls.count(("inspect", path)) == 1


def test_quota_settlement_failure_before_commit_preserves_verified_asset_for_reconciliation():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    quota.fail_before_update = True

    with pytest.raises(AssetUploadReconciliationRequiredError, match="quota settlement is unconfirmed"):
        upload(coordinator, snapshot)

    assert records.record is not None
    assert len(binary.objects) == 2
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.RESERVED
    assert quota.stored.ledger.reserved_bytes == len(b"original") + len(b"preview")


def test_quota_settlement_acknowledgement_loss_is_reported_without_reupload():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    quota.fail_after_update = True

    with pytest.raises(AssetUploadReconciliationRequiredError, match="quota settlement is unconfirmed"):
        upload(coordinator, snapshot)

    assert records.record is not None
    assert len(binary.objects) == 2
    assert quota.stored.ledger.reservations[0].status is QuotaReservationStatus.COMMITTED
    assert quota.stored.ledger.reserved_bytes == 0



def test_concurrent_same_operation_upload_holds_one_lease_across_entire_workflow():
    queue = ProjectMutationQueue()
    guard = queue.guard("talesmith")
    coordinator, quota, counters, binary, records, snapshot = make_coordinator(
        mutation_guard=guard,
    )
    barrier = threading.Barrier(3)
    successes = []
    failures = []

    def run_upload():
        barrier.wait(timeout=3)
        try:
            successes.append(upload(coordinator, snapshot, preview=None))
        except Exception as exc:
            failures.append(exc)

    first = threading.Thread(target=run_upload)
    second = threading.Thread(target=run_upload)
    first.start()
    second.start()
    barrier.wait(timeout=3)
    first.join(timeout=5)
    second.join(timeout=5)

    assert not first.is_alive() and not second.is_alive()
    assert len(successes) == 1
    assert len(failures) == 1
    assert len(counters.states) == 1
    assert len(binary.objects) == 1
    assert records.record == successes[0].record
    reservation = quota.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.COMMITTED
    assert queue._projects == {}



def test_concurrent_distinct_uploads_serialize_quota_asset_ids_and_registry_commits():
    queue = ProjectMutationQueue()
    guard = queue.guard("talesmith")
    stores = {}

    def resolve_record_store(asset_id):
        store = MemoryRecordStore()
        store.path = f"registry/assets/{asset_id}.json"
        stores[asset_id] = store
        return store

    coordinator, quota, counters, binary, _, _ = make_coordinator(
        mutation_guard=guard,
        record_store_resolver=resolve_record_store,
    )
    snapshot = MeasuredUsageSnapshot(
        100, 50, 25, "inventory-before-concurrent-uploads", NOW - timedelta(minutes=1),
    )
    barrier = threading.Barrier(5)
    receipts = []
    failures = []

    def run_upload(index):
        barrier.wait(timeout=3)
        try:
            receipts.append(coordinator.upload(
                f"upload-op-{index}",
                scope=AssetScope("story", "th.fu.mo.ni"),
                purpose_code="bg", file_type_code="img",
                original_filename=f"scene-{index}.webp",
                stored_filename="scene.bin",
                mime_type="image/webp", extension=".webp",
                original_content=f"original-{index}".encode(),
                snapshot=snapshot, message=f"upload scene {index}",
            ))
        except Exception as exc:
            failures.append(exc)

    workers = [threading.Thread(target=run_upload, args=(index,)) for index in range(4)]
    for worker in workers:
        worker.start()
    barrier.wait(timeout=3)
    for worker in workers:
        worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert failures == []
    assert len(receipts) == 4
    asset_ids = {receipt.record.asset_id for receipt in receipts}
    assert len(asset_ids) == 4
    assert len(counters.states) == 1
    counter_state = next(iter(counters.states.values())).state
    assert counter_state.next_serial == 5
    assert len(binary.objects) == 4
    assert set(stores) == asset_ids
    assert all(store.record is not None for store in stores.values())
    reservations = quota.stored.ledger.reservations
    assert len(reservations) == 4
    assert all(item.status is QuotaReservationStatus.COMMITTED for item in reservations)
    assert quota.stored.ledger.reserved_bytes == 0
    assert queue._projects == {}



def test_original_upload_fails_closed_when_readback_is_unavailable_after_provider_commit():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    path = "assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin"
    binary.fail_after_create_path = path
    binary.fail_inspect_path_once = path

    with pytest.raises(AssetUploadReconciliationRequiredError, match="uncertain or partial outcome"):
        upload(coordinator, snapshot, preview=None)

    assert binary.objects[path] == b"original"
    assert records.record is None
    reservation = quota.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert reservation.size_bytes == len(b"original")
    with pytest.raises(AssetUploadReconciliationRequiredError, match="unresolved quota reservation"):
        upload(coordinator, snapshot, preview=None)


def test_preview_upload_fails_closed_when_readback_is_unavailable_after_provider_commit():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    path = "previews/ts-th.fu.mo.ni-bg-img-2912.0001.jpg"
    binary.fail_after_create_path = path
    binary.fail_inspect_path_once = path

    with pytest.raises(AssetUploadReconciliationRequiredError, match="uncertain or partial outcome"):
        upload(coordinator, snapshot)

    assert binary.objects["assets/ts-th.fu.mo.ni-bg-img-2912.0001.bin"] == b"original"
    assert binary.objects[path] == b"preview"
    assert records.record is None
    reservation = quota.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert reservation.size_bytes == len(b"original") + len(b"preview")
    with pytest.raises(AssetUploadReconciliationRequiredError, match="unresolved quota reservation"):
        upload(coordinator, snapshot)



def test_registry_acknowledgement_loss_with_unavailable_readback_keeps_quota_reserved():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    records.fail_after_create = True
    records.fail_load_once = True

    with pytest.raises(
        AssetUploadReconciliationRequiredError,
        match="registry write outcome and read-back are inconclusive",
    ):
        upload(coordinator, snapshot)

    assert records.record is not None
    assert records.loads == 1
    assert len(binary.objects) == 2
    reservation = quota.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RECONCILIATION_REQUIRED
    assert reservation.size_bytes == len(b"original") + len(b"preview")
    assert quota.stored.ledger.reserved_bytes == len(b"original") + len(b"preview")
    with pytest.raises(AssetUploadReconciliationRequiredError, match="unresolved quota reservation"):
        upload(coordinator, snapshot)



def test_quota_settlement_readback_outage_keeps_committed_upload_reserved():
    coordinator, quota, counters, binary, records, snapshot = make_coordinator()
    records.after_create = lambda: setattr(quota, "fail_load_once", True)

    with pytest.raises(
        AssetUploadReconciliationRequiredError,
        match="registry record and binaries are verified but quota settlement is unconfirmed",
    ):
        upload(coordinator, snapshot)

    assert records.record is not None
    assert len(binary.objects) == 2
    reservation = quota.stored.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.RESERVED
    assert reservation.size_bytes == len(b"original") + len(b"preview")
    assert quota.stored.ledger.reserved_bytes == len(b"original") + len(b"preview")
    with pytest.raises(AssetUploadReconciliationRequiredError, match="unresolved quota reservation"):
        upload(coordinator, snapshot)
