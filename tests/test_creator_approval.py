from datetime import datetime, timedelta, timezone

import pytest

from pawn_storage.creator_approval import (
    CreatorApproval, CreatorApprovalDecision, CreatorApprovalRejectedError,
    CreatorApprovalVerificationError, RegisteredCreatorApprovalVerifier,
)
from pawn_storage.project import CreatorIdentity, ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy


NOW = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)
IDENTITY = CreatorIdentity("https://identity.example", "creator-001")


def registration(identity=IDENTITY):
    return ProjectRegistration(
        project_id="talesmith", project_code="ts", repository_owner="TasavvurSmith",
        repository_name="ResourceMason-TS", default_branch="main",
        required_paths=("assets", "previews", "registry/records", "registry/indexes",
                        "registry/state", "audit", "operations/envelopes",
                        "operations/manifests", "operations/bulk-results"),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata", allowed_purpose_codes=("bg",),
        allowed_file_type_codes=("img",), status=ProjectStatus.ACTIVE,
        created_at=NOW, updated_at=NOW, creator_identity=identity,
    )


def approval(*, identity=IDENTITY, decision=CreatorApprovalDecision.APPROVED,
             operation_id="lifecycle-op-0001", approved_at=NOW):
    return CreatorApproval(
        approval_id="approval-0001", project_id="talesmith",
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
        operation_id=operation_id, transition="trash_to_permanently_deleted",
        approver_identity=identity, decision=decision, approved_at=approved_at,
        scope="exact_asset_operation", integrity_reference="signed-approval-proof-1",
    )


class ProofVerifier:
    def __init__(self, result=True):
        self.result = result
        self.calls = 0

    def verify(self, value):
        self.calls += 1
        return self.result


def test_registered_creator_approval_is_verified_and_bound_to_exact_operation():
    proof = ProofVerifier()
    verifier = RegisteredCreatorApprovalVerifier(proof)
    verified = verifier.verify(
        approval(), registration=registration(),
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
        operation_id="lifecycle-op-0001",
        transition="trash_to_permanently_deleted", at=NOW + timedelta(seconds=1),
    )
    assert verified.approval.approval_id == "approval-0001"
    assert CreatorApproval.from_dict(verified.approval.to_dict()) == verified.approval
    assert verified.approval.to_dict()["approver_identity"] == {
        "issuer": "https://identity.example", "subject": "creator-001"
    }
    assert verified.approval.to_json() == verified.approval.to_json()
    assert verified.verification_reference == "signed-approval-proof-1"
    assert proof.calls == 1


def test_non_creator_cannot_approve():
    verifier = RegisteredCreatorApprovalVerifier(ProofVerifier())
    with pytest.raises(CreatorApprovalVerificationError, match="registered creator"):
        verifier.verify(
            approval(identity=CreatorIdentity("https://identity.example", "someone-else")),
            registration=registration(), asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
            operation_id="lifecycle-op-0001", transition="trash_to_permanently_deleted",
            at=NOW + timedelta(seconds=1),
        )


def test_approval_is_bound_to_exact_asset_operation_and_transition():
    verifier = RegisteredCreatorApprovalVerifier(ProofVerifier())
    with pytest.raises(CreatorApprovalVerificationError, match="exact project/asset/operation"):
        verifier.verify(
            approval(operation_id="lifecycle-op-0002"), registration=registration(),
            asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
            operation_id="lifecycle-op-0001",
            transition="trash_to_permanently_deleted", at=NOW + timedelta(seconds=1),
        )


def test_rejected_approval_is_terminal_and_never_verified_as_approved():
    verifier = RegisteredCreatorApprovalVerifier(ProofVerifier())
    with pytest.raises(CreatorApprovalRejectedError):
        verifier.verify(
            approval(decision=CreatorApprovalDecision.REJECTED), registration=registration(),
            asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
            operation_id="lifecycle-op-0001",
            transition="trash_to_permanently_deleted", at=NOW + timedelta(seconds=1),
        )


def test_failed_or_uncertain_proof_verification_fails_closed():
    verifier = RegisteredCreatorApprovalVerifier(ProofVerifier(False))
    with pytest.raises(CreatorApprovalVerificationError, match="not authenticated"):
        verifier.verify(
            approval(), registration=registration(),
            asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
            operation_id="lifecycle-op-0001",
            transition="trash_to_permanently_deleted", at=NOW + timedelta(seconds=1),
        )


def test_registration_without_creator_identity_cannot_approve():
    verifier = RegisteredCreatorApprovalVerifier(ProofVerifier())
    with pytest.raises(CreatorApprovalVerificationError, match="no trusted creator identity"):
        verifier.verify(
            approval(), registration=registration(None),
            asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
            operation_id="lifecycle-op-0001",
            transition="trash_to_permanently_deleted", at=NOW + timedelta(seconds=1),
        )


def test_future_approval_timestamp_is_rejected():
    verifier = RegisteredCreatorApprovalVerifier(ProofVerifier())
    with pytest.raises(CreatorApprovalVerificationError, match="cannot be in the future"):
        verifier.verify(
            approval(approved_at=NOW + timedelta(days=1)), registration=registration(),
            asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
            operation_id="lifecycle-op-0001",
            transition="trash_to_permanently_deleted", at=NOW,
        )



def test_invalid_asset_id_error_is_project_agnostic():
    with pytest.raises(ValueError, match="canonical Asset ID") as raised:
        CreatorApproval(
            approval_id="approval-invalid-0001", project_id="sample-project",
            asset_id="not-a-canonical-id", operation_id="lifecycle-op-0001",
            transition="trash_to_permanently_deleted",
            approver_identity=IDENTITY, decision=CreatorApprovalDecision.APPROVED,
            approved_at=NOW, scope="exact_asset_operation",
            integrity_reference="proof-reference",
        )
    assert "ResourceMason-TS" not in str(raised.value)
    assert "TaleSmith" not in str(raised.value)
