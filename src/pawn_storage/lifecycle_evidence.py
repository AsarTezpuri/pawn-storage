"""Typed lifecycle evidence persisted inside durable operation envelopes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re

from .asset_id import AssetId
from .creator_approval import CreatorApproval

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")
_PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")
_TRANSITIONS = {
    "active_to_trash": ("active", "trash"),
    "trash_to_active": ("trash", "active"),
    "active_to_permanently_deleted": ("active", "permanently_deleted"),
    "trash_to_permanently_deleted": ("trash", "permanently_deleted"),
}
_PERMANENT_DELETE_TRANSITIONS = {
    "active_to_permanently_deleted",
    "trash_to_permanently_deleted",
}


@dataclass(frozen=True, slots=True)
class LifecycleObjectEvidence:
    role: str
    result: str
    provider_id: str | None
    object_path: str | None
    source_path: str | None
    destination_path: str | None
    byte_length: int | None
    sha256: str | None
    verification_method: str
    verified_at: datetime
    provider_response_reference: str

    def __post_init__(self) -> None:
        if self.role not in {"original", "preview"}:
            raise ValueError("object evidence role must be original or preview")
        if self.result not in {"present_verified", "absent_verified", "intentionally_absent", "unknown"}:
            raise ValueError("unsupported lifecycle object evidence result")
        if not isinstance(self.verified_at, datetime) or self.verified_at.tzinfo is None or self.verified_at.utcoffset() is None:
            raise ValueError("object evidence verified_at must be timezone-aware")
        if not isinstance(self.verification_method, str) or not self.verification_method.strip():
            raise ValueError("verification_method must be a non-empty string")
        if not isinstance(self.provider_response_reference, str) or not self.provider_response_reference.strip():
            raise ValueError("provider_response_reference must be a non-empty string")
        for name in ("provider_id", "object_path", "source_path", "destination_path"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be a non-empty string or None")
        if self.byte_length is not None and (
            isinstance(self.byte_length, bool) or not isinstance(self.byte_length, int) or self.byte_length < 0
        ):
            raise ValueError("byte_length must be a non-negative integer or None")
        if self.sha256 is not None and (
            not isinstance(self.sha256, str) or not _SHA256.fullmatch(self.sha256)
        ):
            raise ValueError("sha256 must be a lowercase SHA-256 digest or None")
        if self.result == "intentionally_absent":
            if self.role != "preview" or any(
                getattr(self, name) is not None
                for name in ("provider_id", "object_path", "source_path", "destination_path", "byte_length", "sha256")
            ) or self.verification_method != "not_applicable":
                raise ValueError("intentionally absent evidence is only valid for a preview with no remote object")
        elif not self.provider_id or not self.object_path:
            raise ValueError("remote object evidence requires provider_id and object_path")
        if self.result == "present_verified" and (self.byte_length is None or self.sha256 is None):
            raise ValueError("verified present object requires byte_length and sha256")

    def to_dict(self) -> dict[str, object]:
        return {
            "role": self.role, "result": self.result, "provider_id": self.provider_id,
            "object_path": self.object_path, "source_path": self.source_path,
            "destination_path": self.destination_path, "byte_length": self.byte_length,
            "sha256": self.sha256, "verification_method": self.verification_method,
            "verified_at": self.verified_at.isoformat(),
            "provider_response_reference": self.provider_response_reference,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "LifecycleObjectEvidence":
        if not isinstance(value, dict):
            raise ValueError("lifecycle object evidence must be an object")
        required = {
            "role", "result", "provider_id", "object_path", "source_path",
            "destination_path", "byte_length", "sha256", "verification_method",
            "verified_at", "provider_response_reference",
        }
        if set(value) != required:
            raise ValueError("lifecycle object evidence fields mismatch")
        return cls(
            role=value["role"], result=value["result"], provider_id=value["provider_id"],
            object_path=value["object_path"], source_path=value["source_path"],
            destination_path=value["destination_path"], byte_length=value["byte_length"],
            sha256=value["sha256"], verification_method=value["verification_method"],
            verified_at=datetime.fromisoformat(str(value["verified_at"]).replace("Z", "+00:00")),
            provider_response_reference=value["provider_response_reference"],
        )


@dataclass(frozen=True, slots=True)
class BulkManifestBinding:
    manifest_id: str
    manifest_digest: str
    target_count: int
    target_asset_id: str
    target_expected_revision: int
    transition: str

    def __post_init__(self) -> None:
        if not isinstance(self.manifest_id, str) or not _SAFE_ID.fullmatch(self.manifest_id):
            raise ValueError("manifest_id must be an 8-128 character safe identifier")
        try:
            AssetId.parse(self.target_asset_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("target_asset_id must be a canonical Asset ID") from exc
        if not isinstance(self.manifest_digest, str) or not _SHA256.fullmatch(self.manifest_digest):
            raise ValueError("manifest_digest must be a lowercase SHA-256 digest")
        if isinstance(self.target_count, bool) or not isinstance(self.target_count, int) or self.target_count < 1:
            raise ValueError("target_count must be positive")
        if isinstance(self.target_expected_revision, bool) or not isinstance(self.target_expected_revision, int) or self.target_expected_revision < 1:
            raise ValueError("target_expected_revision must be positive")
        if self.transition not in _TRANSITIONS:
            raise ValueError("unsupported bulk manifest transition")

    def to_dict(self) -> dict[str, object]:
        return {
            "manifest_id": self.manifest_id, "manifest_digest": self.manifest_digest,
            "target_count": self.target_count, "target_asset_id": self.target_asset_id,
            "target_expected_revision": self.target_expected_revision,
            "transition": self.transition,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "BulkManifestBinding":
        if not isinstance(value, dict):
            raise ValueError("bulk manifest binding must be an object")
        required = {
            "manifest_id", "manifest_digest", "target_count", "target_asset_id",
            "target_expected_revision", "transition",
        }
        if set(value) != required:
            raise ValueError("bulk manifest binding fields mismatch")
        return cls(**value)


def calculate_lifecycle_request_fingerprint(
    *,
    project_id: str,
    operation_id: str,
    asset_id: str,
    transition: str,
    expected_asset_revision: int,
    reason: str,
    approval: CreatorApproval | None = None,
    bulk_manifest: "BulkManifestBinding | None" = None,
) -> str:
    """Hash immutable lifecycle intent, excluding mutable execution outcomes."""
    payload = {
        "project_id": project_id,
        "operation_id": operation_id,
        "asset_id": asset_id,
        "transition": transition,
        "expected_asset_revision": expected_asset_revision,
        "reason": reason,
        "approval": approval.to_dict() if approval is not None else None,
        "bulk_manifest": bulk_manifest.to_dict() if bulk_manifest is not None else None,
    }
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True, slots=True)
class LifecycleOperationEvidence:
    project_id: str
    operation_id: str
    asset_id: str
    transition: str
    from_status: str
    to_status: str
    expected_asset_revision: int
    request_fingerprint: str
    reason: str
    approval: CreatorApproval | None
    objects: tuple[LifecycleObjectEvidence, LifecycleObjectEvidence]
    bulk_manifest: BulkManifestBinding | None = None
    schema_version: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.schema_version, bool) or self.schema_version != 1:
            raise ValueError("unsupported lifecycle evidence schema version")
        if not isinstance(self.project_id, str) or not _PROJECT_ID.fullmatch(self.project_id):
            raise ValueError("lifecycle evidence project_id must be canonical")
        if not isinstance(self.operation_id, str) or not _SAFE_ID.fullmatch(self.operation_id):
            raise ValueError("lifecycle evidence operation_id must be a safe identifier")
        try:
            AssetId.parse(self.asset_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("lifecycle evidence asset_id must be canonical") from exc
        if self.transition not in _TRANSITIONS or (self.from_status, self.to_status) != _TRANSITIONS[self.transition]:
            raise ValueError("lifecycle transition and status pair do not match approved contract")
        if isinstance(self.expected_asset_revision, bool) or not isinstance(self.expected_asset_revision, int) or self.expected_asset_revision < 1:
            raise ValueError("expected_asset_revision must be positive")
        if not isinstance(self.reason, str) or not self.reason.strip() or len(self.reason) > 1024:
            raise ValueError("lifecycle operation reason must be non-empty and at most 1024 characters")
        if not isinstance(self.request_fingerprint, str) or not _SHA256.fullmatch(self.request_fingerprint):
            raise ValueError("request_fingerprint must be a lowercase SHA-256 digest")
        if not isinstance(self.objects, tuple) or len(self.objects) != 2 or any(
            not isinstance(item, LifecycleObjectEvidence) for item in self.objects
        ):
            raise ValueError("lifecycle evidence requires typed original and preview object entries")
        if {item.role for item in self.objects} != {"original", "preview"}:
            raise ValueError("lifecycle evidence requires exactly one original and one preview entry")
        for item in self.objects:
            if self.transition in _PERMANENT_DELETE_TRANSITIONS:
                if item.role == "original" and item.result not in {"absent_verified", "unknown"}:
                    raise ValueError("permanent deletion requires original absence proof or unknown outcome")
                if item.role == "preview" and item.result not in {"absent_verified", "unknown", "intentionally_absent"}:
                    raise ValueError("permanent deletion preview must be absent, unknown, or intentionally absent")
                if item.result == "absent_verified" and (
                    item.object_path != item.source_path or item.destination_path is not None
                ):
                    raise ValueError("permanent deletion absence evidence must bind the source path only")
            else:
                if item.role == "original" and item.result not in {"present_verified", "unknown"}:
                    raise ValueError("lifecycle move requires original destination verification or unknown outcome")
                if item.role == "preview" and item.result not in {"present_verified", "unknown", "intentionally_absent"}:
                    raise ValueError("lifecycle move preview must be verified, unknown, or intentionally absent")
                if item.result == "present_verified" and (
                    item.object_path != item.destination_path or not item.source_path or not item.destination_path
                ):
                    raise ValueError("present lifecycle object evidence must bind source and destination paths")
        if self.transition in _PERMANENT_DELETE_TRANSITIONS:
            if not isinstance(self.approval, CreatorApproval):
                raise ValueError("permanent deletion requires creator approval evidence")
            if (
                self.approval.project_id != self.project_id
                or self.approval.operation_id != self.operation_id
                or self.approval.asset_id != self.asset_id
                or self.approval.transition != self.transition
            ):
                raise ValueError("creator approval is not bound to this lifecycle operation")
        elif self.approval is not None:
            raise ValueError("creator approval is only valid for permanent deletion")
        if self.bulk_manifest is not None:
            if self.bulk_manifest.target_asset_id != self.asset_id:
                raise ValueError("bulk manifest binding target does not match lifecycle Asset ID")
            if self.bulk_manifest.target_expected_revision != self.expected_asset_revision:
                raise ValueError("bulk manifest binding revision does not match lifecycle revision")
            if self.bulk_manifest.transition != self.transition:
                raise ValueError("bulk manifest binding transition does not match lifecycle transition")
        expected_fingerprint = calculate_lifecycle_request_fingerprint(
            project_id=self.project_id, operation_id=self.operation_id,
            asset_id=self.asset_id, transition=self.transition,
            expected_asset_revision=self.expected_asset_revision,
            reason=self.reason, approval=self.approval, bulk_manifest=self.bulk_manifest,
        )
        if self.request_fingerprint != expected_fingerprint:
            raise ValueError("request_fingerprint does not match immutable lifecycle intent")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version, "project_id": self.project_id,
            "operation_id": self.operation_id, "asset_id": self.asset_id,
            "transition": self.transition, "from_status": self.from_status,
            "to_status": self.to_status,
            "expected_asset_revision": self.expected_asset_revision,
            "request_fingerprint": self.request_fingerprint,
            "reason": self.reason,
            "approval": self.approval.to_dict() if self.approval else None,
            "objects": [item.to_dict() for item in self.objects],
            "bulk_manifest": self.bulk_manifest.to_dict() if self.bulk_manifest else None,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "LifecycleOperationEvidence":
        if not isinstance(value, dict):
            raise ValueError("lifecycle evidence must be an object")
        required = {
            "schema_version", "project_id", "operation_id", "asset_id", "transition",
            "from_status", "to_status", "expected_asset_revision", "request_fingerprint",
            "reason", "approval", "objects",
        }
        optional = {"bulk_manifest"}
        if not required.issubset(value) or set(value) - required - optional:
            raise ValueError("lifecycle evidence fields mismatch")
        objects = value.get("objects")
        if not isinstance(objects, list):
            raise ValueError("lifecycle evidence objects must be an array")
        approval = value.get("approval")
        bulk = value.get("bulk_manifest")
        return cls(
            project_id=value["project_id"], operation_id=value["operation_id"],
            asset_id=value["asset_id"], transition=value["transition"],
            from_status=value["from_status"], to_status=value["to_status"],
            expected_asset_revision=value["expected_asset_revision"],
            request_fingerprint=value["request_fingerprint"],
            reason=value["reason"],
            approval=CreatorApproval.from_dict(approval) if isinstance(approval, dict) else None,
            objects=tuple(LifecycleObjectEvidence.from_dict(item) for item in objects),
            bulk_manifest=BulkManifestBinding.from_dict(bulk) if isinstance(bulk, dict) else None,
            schema_version=value.get("schema_version", 1),
        )
