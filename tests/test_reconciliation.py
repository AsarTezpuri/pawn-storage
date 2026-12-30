from datetime import datetime, timezone
from itertools import product

import pytest

from pawn_storage.operation_envelope import OperationEnvelope, OperationStatus
from pawn_storage.reconciliation import (
    EvidenceState, ReconciliationEvidence, assess_reconciliation,
)

STAMP = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)


def flagged():
    return OperationEnvelope(
        operation_id="operation-0002", project_id="talesmith",
        operation_type="asset-upload", actor_id="host-user",
        created_at=STAMP, updated_at=STAMP,
    ).require_reconciliation(at=STAMP, evidence_reference="uncertain")


def evidence(remote, registry, audit):
    return ReconciliationEvidence(
        remote, registry, audit, "remote-inspection",
        "registry-inspection", "audit-inspection",
    )


def test_reconciles_only_the_highest_consistent_checkpoint():
    result = assess_reconciliation(
        flagged(),
        evidence(EvidenceState.CONFIRMED, EvidenceState.CONFIRMED, EvidenceState.ABSENT),
    )
    assert result.resolved
    assert result.target_status is OperationStatus.REGISTRY_COMMITTED
    assert result.evidence_references == ("remote-inspection", "registry-inspection")


def test_all_confirmed_reaches_audit_committed():
    result = assess_reconciliation(
        flagged(),
        evidence(EvidenceState.CONFIRMED, EvidenceState.CONFIRMED, EvidenceState.CONFIRMED),
    )
    assert result.target_status is OperationStatus.AUDIT_COMMITTED


def test_downstream_confirmation_without_prerequisite_is_unresolved():
    result = assess_reconciliation(
        flagged(),
        evidence(EvidenceState.UNKNOWN, EvidenceState.CONFIRMED, EvidenceState.ABSENT),
    )
    assert not result.resolved
    assert "prerequisites" in result.unresolved_reason


def test_absent_remote_with_confirmed_registry_is_unresolved():
    result = assess_reconciliation(
        flagged(),
        evidence(EvidenceState.ABSENT, EvidenceState.CONFIRMED, EvidenceState.ABSENT),
    )
    assert not result.resolved


def test_all_unknown_does_not_guess_or_retry_side_effects():
    result = assess_reconciliation(
        flagged(),
        evidence(EvidenceState.UNKNOWN, EvidenceState.UNKNOWN, EvidenceState.UNKNOWN),
    )
    assert not result.resolved
    assert result.evidence_references == ()


def test_all_absent_proves_no_checkpoint_was_committed():
    result = assess_reconciliation(
        flagged(),
        evidence(EvidenceState.ABSENT, EvidenceState.ABSENT, EvidenceState.ABSENT),
    )
    assert result.target_status is OperationStatus.PREPARED
    assert len(result.evidence_references) == 3


def test_reconciliation_requires_distinct_evidence_references():
    with pytest.raises(ValueError, match="identify the evidence"):
        ReconciliationEvidence(
            EvidenceState.UNKNOWN, EvidenceState.UNKNOWN, EvidenceState.UNKNOWN,
            "", "registry", "audit",
        )



def test_reconciliation_evidence_state_matrix_never_advances_past_proven_prefix():
    states = tuple(EvidenceState)
    for remote, registry, audit in product(states, repeat=3):
        result = assess_reconciliation(flagged(), evidence(remote, registry, audit))

        if (remote, registry, audit) == (
            EvidenceState.ABSENT, EvidenceState.ABSENT, EvidenceState.ABSENT,
        ):
            expected = OperationStatus.PREPARED
        elif remote is EvidenceState.CONFIRMED and registry is EvidenceState.CONFIRMED:
            expected = (
                OperationStatus.AUDIT_COMMITTED
                if audit is EvidenceState.CONFIRMED
                else OperationStatus.REGISTRY_COMMITTED
            )
        elif remote is EvidenceState.CONFIRMED and registry is not EvidenceState.CONFIRMED:
            expected = (
                OperationStatus.REMOTE_VERIFIED
                if audit is not EvidenceState.CONFIRMED
                else None
            )
        else:
            expected = None

        assert result.resolved is (expected is not None), (
            remote, registry, audit, result
        )
        if expected is not None:
            assert result.target_status is expected
        else:
            assert result.unresolved_reason
            assert result.evidence_references == ()
