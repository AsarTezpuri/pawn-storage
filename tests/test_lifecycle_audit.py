from datetime import date, datetime, timezone

import pytest

from pawn_storage.audit import AuditEventConflictError
from pawn_storage.lifecycle import AssetLifecycleReceipt
from pawn_storage.lifecycle_audit import record_lifecycle_audit
from pawn_storage.registry import AssetRecord, AssetScope, AssetStatus, DuplicateMetadata


STAMP = datetime(2026, 12, 29, tzinfo=timezone.utc)


def record(status):
    return AssetRecord(
        asset_id="ts-th-bg-img-2912.0001", project_id="talesmith",
        scope=AssetScope(kind="story", story_code="th"),
        purpose_code="bg", file_type_code="img",
        original_filename="source.png", stored_filename="asset.png",
        mime_type="image/png", extension=".png", size_bytes=12,
        sha256="a" * 64, uploaded_at=STAMP, upload_date_local=date(2026, 12, 29),
        repository_path="assets/asset.png", status=status, operation_id="upload-1",
        created_at=STAMP, updated_at=STAMP,
        duplicate=DuplicateMetadata(None, "not-reviewed"),
    )


class FakeStore:
    def __init__(self):
        self.events = {}

    def append(self, event, *, message="Append audit event"):
        if event.event_id in self.events and self.events[event.event_id] != event:
            raise AuditEventConflictError("collision")
        self.events[event.event_id] = event
        return event


def test_lifecycle_receipt_becomes_verified_immutable_event():
    previous, current = record(AssetStatus.ACTIVE), record(AssetStatus.TRASH)
    receipt = AssetLifecycleReceipt(
        previous, current, "creator-1", "duplicate cleanup",
        datetime(2026, 12, 29, 12, tzinfo=timezone.utc), "move-receipt-1",
    )
    store = FakeStore()
    first = record_lifecycle_audit(
        receipt, event_id="evt-000001", operation_id="op-trash-1", store=store
    )
    second = record_lifecycle_audit(
        receipt, event_id="evt-000001", operation_id="op-trash-1", store=store
    )
    assert first == second
    assert first.event_type == "asset.lifecycle.trash"
    assert first.outcome == "verified"
    assert first.evidence_references == ("move-receipt-1",)


def test_audit_rejects_event_id_reuse_for_different_operation():
    previous, current = record(AssetStatus.ACTIVE), record(AssetStatus.TRASH)
    receipt = AssetLifecycleReceipt(
        previous, current, "creator-1", "cleanup",
        datetime(2026, 12, 29, 12, tzinfo=timezone.utc), "receipt-1",
    )
    store = FakeStore()
    record_lifecycle_audit(receipt, event_id="evt-000001", operation_id="op-1", store=store)
    with pytest.raises(AuditEventConflictError):
        record_lifecycle_audit(receipt, event_id="evt-000001", operation_id="op-2", store=store)


def test_already_applied_receipt_can_recover_missing_audit_event():
    current = record(AssetStatus.TRASH)
    receipt = AssetLifecycleReceipt(
        current, current, "creator-1", "cleanup",
        datetime(2026, 12, 29, 12, tzinfo=timezone.utc), "receipt-1", True,
    )
    stored = record_lifecycle_audit(
        receipt, event_id="evt-000002", operation_id="op-2", store=FakeStore()
    )
    assert stored.event_type == "asset.lifecycle.trash"
