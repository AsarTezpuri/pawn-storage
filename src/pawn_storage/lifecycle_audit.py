"""Translate committed lifecycle receipts into immutable audit events.

Call this only after the registry transition has been verified. The caller must
reuse the same event_id and operation_id when reconciling an uncertain append.
"""

from __future__ import annotations

from typing import Protocol

from .audit import AuditEvent, StoredAuditEvent
from .lifecycle import AssetLifecycleReceipt
from .registry import AssetStatus


class AuditEventAppender(Protocol):
    def append(self, event: AuditEvent, *, message: str = "Append audit event") -> StoredAuditEvent: ...


_EVENT_TYPES = {
    AssetStatus.TRASH: "asset.lifecycle.trash",
    AssetStatus.ACTIVE: "asset.lifecycle.restore",
    AssetStatus.PERMANENTLY_DELETED: "asset.lifecycle.permanent-delete",
}


def record_lifecycle_audit(
    receipt: AssetLifecycleReceipt,
    *,
    event_id: str,
    operation_id: str,
    store: AuditEventAppender,
) -> StoredAuditEvent:
    """Append the audit event for a verified lifecycle receipt.

    This deliberately does not roll back a registry update if the audit write
    fails. Retrying with the same IDs is safe because the audit store verifies
    identical event content and rejects event-ID collisions.
    """
    if not isinstance(receipt, AssetLifecycleReceipt):
        raise ValueError("receipt must be an AssetLifecycleReceipt")
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id must be a stable non-empty identifier")
    if not isinstance(operation_id, str) or not operation_id.strip():
        raise ValueError("operation_id must be a stable non-empty identifier")
    if store is None or not callable(getattr(store, "append", None)):
        raise ValueError("store must provide append(event, message=...)")

    previous = receipt.previous_record
    current = receipt.current_record
    if previous.project_id != current.project_id:
        raise ValueError("lifecycle receipt cannot cross project boundaries")
    if previous.asset_id != current.asset_id:
        raise ValueError("lifecycle receipt cannot change asset identity")
    if previous == current and not receipt.already_applied:
        raise ValueError("unchanged lifecycle receipt must be marked already_applied")

    event_type = _EVENT_TYPES.get(current.status)
    if event_type is None:
        raise ValueError("unsupported lifecycle target status")
    if current.status is previous.status and not receipt.already_applied:
        raise ValueError("lifecycle receipt does not describe a status transition")

    event = AuditEvent(
        event_id=event_id,
        project_id=current.project_id,
        event_type=event_type,
        occurred_at=receipt.transition_at,
        actor_id=receipt.actor_id,
        operation_id=operation_id,
        outcome="verified",
        summary=(
            f"Asset {current.asset_id} lifecycle status "
            f"{previous.status.value} -> {current.status.value}; "
            f"reason: {receipt.reason}"
        ),
        evidence_references=(receipt.evidence_reference,),
    )
    return store.append(event, message=f"Record {event_type} audit event")
