"""Evidence-only reconciliation decisions for interrupted storage operations.

This module never performs remote writes. It classifies independently observed
remote, registry and audit state, then returns the highest provable checkpoint.
The caller must persist the returned envelope with compare-and-swap and must
not repeat a non-idempotent side effect while evidence remains uncertain.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .operation_envelope import OperationEnvelope, OperationStatus


class EvidenceState(str, Enum):
    CONFIRMED = "confirmed"
    ABSENT = "absent"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ReconciliationEvidence:
    """Independent observations; references identify durable supporting evidence."""

    remote: EvidenceState
    registry: EvidenceState
    audit: EvidenceState
    remote_reference: str
    registry_reference: str
    audit_reference: str

    def __post_init__(self) -> None:
        for name in ("remote", "registry", "audit"):
            if not isinstance(getattr(self, name), EvidenceState):
                raise ValueError(f"{name} must be an EvidenceState")
        for name in ("remote_reference", "registry_reference", "audit_reference"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must identify the evidence inspected")


@dataclass(frozen=True, slots=True)
class ReconciliationDecision:
    target_status: OperationStatus | None
    evidence_references: tuple[str, ...]
    unresolved_reason: str | None

    @property
    def resolved(self) -> bool:
        return self.target_status is not None


def assess_reconciliation(
    envelope: OperationEnvelope, evidence: ReconciliationEvidence
) -> ReconciliationDecision:
    """Return a safe checkpoint from a consistent evidence prefix, or unresolved.

    The order is remote, registry, audit. A later system cannot be confirmed
    while an earlier prerequisite is absent or unknown. Contradictory evidence
    is never converted into a success state.
    """
    if not isinstance(envelope, OperationEnvelope):
        raise ValueError("envelope must be an OperationEnvelope")
    if envelope.status is not OperationStatus.RECONCILIATION_REQUIRED:
        raise ValueError("operation must first be marked reconciliation_required")
    if not isinstance(evidence, ReconciliationEvidence):
        raise ValueError("evidence must be ReconciliationEvidence")

    states = (evidence.remote, evidence.registry, evidence.audit)
    refs = (
        evidence.remote_reference,
        evidence.registry_reference,
        evidence.audit_reference,
    )
    if len(set(refs)) != len(refs):
        return ReconciliationDecision(None, (), "evidence references must be distinct")

    # Confirmed checkpoints must form a prefix. Unknown evidence blocks any
    # inference about later checkpoints; an absent prerequisite contradicts
    # any confirmed downstream checkpoint.
    confirmed = [state is EvidenceState.CONFIRMED for state in states]
    absent = [state is EvidenceState.ABSENT for state in states]
    for index, state in enumerate(states):
        if state is EvidenceState.CONFIRMED and any(
            prior is not EvidenceState.CONFIRMED for prior in states[:index]
        ):
            return ReconciliationDecision(
                None, (), "downstream state is confirmed without all prerequisites"
            )
        if state is EvidenceState.ABSENT and any(confirmed[index + 1 :]):
            return ReconciliationDecision(
                None, (), "confirmed downstream state contradicts an absent prerequisite"
            )

    prefix = 0
    for state in states:
        if state is EvidenceState.CONFIRMED:
            prefix += 1
        else:
            break
    if any(state is EvidenceState.UNKNOWN for state in states[:prefix]):
        return ReconciliationDecision(None, (), "evidence is incomplete")

    targets = (
        OperationStatus.PREPARED,
        OperationStatus.REMOTE_VERIFIED,
        OperationStatus.REGISTRY_COMMITTED,
        OperationStatus.AUDIT_COMMITTED,
    )
    target = targets[prefix]
    selected_refs = tuple(refs[:prefix])
    if target is OperationStatus.PREPARED:
        # Returning to prepared is safe only when every authoritative layer
        # was explicitly inspected and found absent.
        if not all(absent):
            return ReconciliationDecision(None, (), "operation absence is not proven across all layers")
        selected_refs = tuple(refs)
    return ReconciliationDecision(target, selected_refs, None)
