import base64
from datetime import datetime, timezone

import pytest

from pawn_storage.persistence import ContentsHTTPError
from pawn_storage.quota_persistence import (
    GitHubContentsQuotaReservationStore,
    QuotaLedgerAlreadyExistsError,
    QuotaLedgerConflictError,
    QuotaLedgerContentError,
    QuotaLedgerPermissionError,
    QuotaLedgerRateLimitError,
)
from pawn_storage.quota_reservations import (
    QuotaReservationLedger,
    QuotaReservationStatus,
)


NOW = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 29, 1, 45, tzinfo=timezone.utc)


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


def make_store(transport):
    return GitHubContentsQuotaReservationStore(
        owner="codistic-pawn", repository="TS-assets", branch="main",
        project_id="talesmith", transport=transport,
    )


def test_reserve_is_idempotent_and_tracks_integer_bytes():
    ledger = QuotaReservationLedger("talesmith")
    updated, first = ledger.reserve("op-1", 1_250_000, created_at=NOW)
    repeated, same = updated.reserve("op-1", 1_250_000, created_at=LATER)
    assert repeated is updated
    assert same == first
    assert updated.reserved_bytes == 1_250_000
    with pytest.raises(ValueError):
        updated.reserve("op-1", 2_000_000, created_at=LATER)


@pytest.mark.parametrize("bad", [True, 1.5, -1, "100"])
def test_reservation_rejects_non_integer_or_negative_bytes(bad):
    with pytest.raises(ValueError):
        QuotaReservationLedger("talesmith").reserve("op-1", bad, created_at=NOW)


def test_uncertain_reservation_remains_counted_until_confirmed():
    ledger, _ = QuotaReservationLedger("talesmith").reserve("op-1", 900, created_at=NOW)
    uncertain = ledger.mark_reconciliation_required("op-1")
    assert uncertain.reserved_bytes == 900
    assert uncertain.reservations[0].status == QuotaReservationStatus.RECONCILIATION_REQUIRED
    released = uncertain.resolve(
        "op-1", outcome=QuotaReservationStatus.RELEASED,
        resolved_at=LATER, evidence="remote upload confirmed absent",
    )
    assert released.reserved_bytes == 0
    assert released.reservations[0].status == QuotaReservationStatus.RELEASED


def test_verified_commit_transfers_accounting_to_measured_inventory():
    ledger, _ = QuotaReservationLedger("talesmith").reserve("op-1", 1200, created_at=NOW)
    committed = ledger.resolve(
        "op-1", outcome=QuotaReservationStatus.COMMITTED,
        resolved_at=LATER, evidence="asset file and registry record verified",
    )
    assert committed.reserved_bytes == 0
    assert committed.reservations[0].status == QuotaReservationStatus.COMMITTED
    assert committed.reservations[0].resolution_evidence


def test_resolution_is_idempotent_and_cannot_be_reversed():
    ledger, _ = QuotaReservationLedger("talesmith").reserve("op-1", 100, created_at=NOW)
    released = ledger.resolve(
        "op-1", outcome=QuotaReservationStatus.RELEASED,
        resolved_at=LATER, evidence="confirmed failure",
    )
    assert released.resolve(
        "op-1", outcome=QuotaReservationStatus.RELEASED,
        resolved_at=LATER, evidence="same confirmed failure",
    ) is released
    with pytest.raises(ValueError):
        released.resolve(
            "op-1", outcome=QuotaReservationStatus.COMMITTED,
            resolved_at=LATER, evidence="conflicting outcome",
        )


def test_ledger_json_round_trip_and_exact_schema():
    ledger, _ = QuotaReservationLedger("talesmith").reserve("op-1", 100, created_at=NOW)
    assert QuotaReservationLedger.from_json(ledger.to_json()) == ledger
    document = ledger.to_dict()
    document["unexpected"] = "field"
    with pytest.raises(ValueError):
        QuotaReservationLedger.from_dict(document)


def test_store_create_load_update_and_sha_guard():
    transport = FakeTransport()
    store = make_store(transport)
    assert store.load() is None
    initial = QuotaReservationLedger("talesmith")
    first_sha = store.create(initial, message="create quota ledger")
    loaded = store.load()
    assert loaded.ledger == initial and loaded.blob_sha == first_sha

    updated, _ = initial.reserve("op-1", 1200, created_at=NOW)
    second_sha = store.update(
        updated, expected_sha=first_sha, message="reserve quota bytes"
    )
    assert second_sha != first_sha
    assert transport.calls[-1][2]["sha"] == first_sha
    assert store.load().ledger == updated


def test_store_rejects_overwrite_and_stale_update():
    transport = FakeTransport()
    store = make_store(transport)
    ledger = QuotaReservationLedger("talesmith")
    store.create(ledger, message="create")
    with pytest.raises(QuotaLedgerAlreadyExistsError):
        store.create(ledger, message="overwrite")
    with pytest.raises(QuotaLedgerConflictError):
        store.update(ledger, expected_sha="stale", message="stale update")


def test_store_rejects_malformed_remote_content():
    transport = FakeTransport()
    store = make_store(transport)
    transport.files[store._url] = {
        "content": base64.b64encode(b"{bad").decode("ascii"),
        "encoding": "base64",
        "sha": "blob",
    }
    with pytest.raises(QuotaLedgerContentError):
        store.load()


@pytest.mark.parametrize("status,error", [
    (401, QuotaLedgerPermissionError),
    (403, QuotaLedgerPermissionError),
    (429, QuotaLedgerRateLimitError),
])
def test_store_maps_http_errors(status, error):
    transport = FakeTransport()
    transport.failure = ContentsHTTPError(status)
    with pytest.raises(error):
        make_store(transport).load()


def test_store_enforces_project_isolation():
    transport = FakeTransport()
    store = make_store(transport)
    with pytest.raises(ValueError):
        store.create(QuotaReservationLedger("another-project"), message="foreign")
