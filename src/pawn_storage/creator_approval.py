"""Verified, project-owner-bound creator approvals for permanent deletion."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import json
import re
from typing import Protocol

from .asset_id import AssetId
from .project import CreatorIdentity, ProjectRegistration


_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")
_PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")


class CreatorApprovalError(ValueError):
    """Base error for invalid or unverified creator approval."""


class CreatorApprovalRejectedError(CreatorApprovalError):
    """The registered creator rejected the requested permanent deletion."""


class CreatorApprovalVerificationError(CreatorApprovalError):
    """The trusted host could not verify the approval proof."""


class CreatorApprovalDecision(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class CreatorApproval:
    approval_id: str
    project_id: str
    asset_id: str
    operation_id: str
    transition: str
    approver_identity: CreatorIdentity
    decision: CreatorApprovalDecision
    approved_at: datetime
    scope: str
    integrity_reference: str
    reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.approval_id, str) or not _SAFE_ID.fullmatch(self.approval_id):
            raise ValueError("approval_id must be an 8-128 character safe identifier")
        if not isinstance(self.project_id, str) or not _PROJECT_ID.fullmatch(self.project_id):
            raise ValueError("approval project_id must be canonical")
        try:
            AssetId.parse(self.asset_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("approval asset_id must be a canonical Asset ID") from exc
        if not isinstance(self.operation_id, str) or not _SAFE_ID.fullmatch(self.operation_id):
            raise ValueError("approval operation_id must be an 8-128 character safe identifier")
        if self.transition not in {
            "active_to_permanently_deleted",
            "trash_to_permanently_deleted",
        }:
            raise ValueError("creator approval is only valid for direct or legacy permanent deletion")
        if not isinstance(self.approver_identity, CreatorIdentity):
            raise ValueError("approver_identity must be a CreatorIdentity")
        if not isinstance(self.decision, CreatorApprovalDecision):
            raise ValueError("decision must be a CreatorApprovalDecision")
        if not isinstance(self.approved_at, datetime) or self.approved_at.tzinfo is None or self.approved_at.utcoffset() is None:
            raise ValueError("approved_at must be timezone-aware")
        if self.scope != "exact_asset_operation":
            raise ValueError("creator approval scope must be exact_asset_operation")
        if not isinstance(self.integrity_reference, str) or not self.integrity_reference.strip():
            raise ValueError("integrity_reference must be a non-empty string")
        if self.reason is not None and not isinstance(self.reason, str):
            raise ValueError("reason must be a string or None")

    def to_dict(self) -> dict[str, object]:
        value = {
            "approval_id": self.approval_id,
            "project_id": self.project_id,
            "asset_id": self.asset_id,
            "operation_id": self.operation_id,
            "transition": self.transition,
            "approver_identity": {
                "issuer": self.approver_identity.issuer,
                "subject": self.approver_identity.subject,
            },
            "decision": self.decision.value,
            "approved_at": self.approved_at.isoformat(),
            "scope": self.scope,
            "integrity_reference": self.integrity_reference,
        }
        if self.reason is not None:
            value["reason"] = self.reason
        return value

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "CreatorApproval":
        if not isinstance(value, dict):
            raise ValueError("creator approval must be an object")
        expected = {
            "approval_id", "project_id", "asset_id", "operation_id", "transition",
            "approver_identity", "decision", "approved_at", "scope", "integrity_reference",
        }
        optional = {"reason"}
        if not expected.issubset(value) or set(value) - expected - optional:
            raise ValueError("creator approval fields mismatch")
        identity = value["approver_identity"]
        if not isinstance(identity, dict):
            raise ValueError("approver_identity must be an object")
        return cls(
            approval_id=value["approval_id"], project_id=value["project_id"],
            asset_id=value["asset_id"], operation_id=value["operation_id"],
            transition=value["transition"],
            approver_identity=CreatorIdentity(**identity),
            decision=CreatorApprovalDecision(value["decision"]),
            approved_at=datetime.fromisoformat(str(value["approved_at"]).replace("Z", "+00:00")),
            scope=value["scope"], integrity_reference=value["integrity_reference"],
            reason=value.get("reason"),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class VerifiedCreatorApproval:
    approval: CreatorApproval
    verification_reference: str

    def __post_init__(self) -> None:
        if not isinstance(self.approval, CreatorApproval):
            raise ValueError("approval must be a CreatorApproval")
        if not isinstance(self.verification_reference, str) or not self.verification_reference.strip():
            raise ValueError("verification_reference must be a non-empty string")


class ApprovalProofVerifier(Protocol):
    """Trusted host adapter that verifies the approval's authenticated proof."""

    def verify(self, approval: CreatorApproval) -> bool:
        """Return True only when the approval proof is cryptographically/authentically verified."""


class RegisteredCreatorApprovalVerifier:
    """Bind a verified approval to the registered creator and exact operation."""

    def __init__(self, proof_verifier: ApprovalProofVerifier) -> None:
        if proof_verifier is None or not callable(getattr(proof_verifier, "verify", None)):
            raise ValueError("proof_verifier must provide verify(approval)")
        self.proof_verifier = proof_verifier

    def verify(
        self,
        approval: CreatorApproval,
        *,
        registration: ProjectRegistration,
        asset_id: str,
        operation_id: str,
        transition: str,
        at: datetime,
    ) -> VerifiedCreatorApproval:
        if not isinstance(approval, CreatorApproval):
            raise CreatorApprovalVerificationError("a structured CreatorApproval is required")
        if not isinstance(registration, ProjectRegistration):
            raise CreatorApprovalVerificationError("trusted project registration is required")
        if registration.creator_identity is None:
            raise CreatorApprovalVerificationError("project registration has no trusted creator identity")
        if approval.approver_identity != registration.creator_identity:
            raise CreatorApprovalVerificationError("only the registered creator may approve permanent deletion")
        if (
            approval.project_id != registration.project_id
            or approval.asset_id != asset_id
            or approval.operation_id != operation_id
            or approval.transition != transition
        ):
            raise CreatorApprovalVerificationError("approval is not bound to this exact project/asset/operation/transition")
        if approval.decision is CreatorApprovalDecision.REJECTED:
            raise CreatorApprovalRejectedError("registered creator rejected permanent deletion")
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
            raise CreatorApprovalVerificationError("verification time must be timezone-aware")
        if approval.approved_at > at:
            raise CreatorApprovalVerificationError("approval timestamp cannot be in the future")
        try:
            verified = self.proof_verifier.verify(approval)
        except Exception as exc:
            raise CreatorApprovalVerificationError("approval proof verification failed") from exc
        if verified is not True:
            raise CreatorApprovalVerificationError("approval proof was not authenticated")
        return VerifiedCreatorApproval(approval, approval.integrity_reference)
