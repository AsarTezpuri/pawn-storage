"""Durable, revisioned operation envelopes for host-side recovery.

An envelope records intent and verified checkpoints; it is not a transaction
across remote binaries, registry commits and audit commits.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from urllib.parse import quote

from .lifecycle_evidence import LifecycleOperationEvidence
from .persistence import (
    ContentsHTTPError, ContentsTransport, RegistrationConflictError,
    RegistrationContentError, RegistrationRemoteError,
)

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")
_PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")


class OperationStatus(str, Enum):
    PREPARED = "prepared"
    REMOTE_STARTED = "remote_started"
    REMOTE_VERIFIED = "remote_verified"
    REGISTRY_COMMITTED = "registry_committed"
    AUDIT_COMMITTED = "audit_committed"
    RECONCILIATION_REQUIRED = "reconciliation_required"


_ORDER = (
    OperationStatus.PREPARED,
    OperationStatus.REMOTE_STARTED,
    OperationStatus.REMOTE_VERIFIED,
    OperationStatus.REGISTRY_COMMITTED,
    OperationStatus.AUDIT_COMMITTED,
)


@dataclass(frozen=True, slots=True)
class OperationEnvelope:
    operation_id: str
    project_id: str
    operation_type: str
    actor_id: str
    created_at: datetime
    updated_at: datetime
    status: OperationStatus = OperationStatus.PREPARED
    revision: int = 1
    evidence_references: tuple[str, ...] = ()
    lifecycle_evidence: LifecycleOperationEvidence | None = None
    schema_version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, str) or not _SAFE_ID.fullmatch(self.operation_id):
            raise ValueError("operation_id must be an 8-128 character safe identifier")
        if not isinstance(self.project_id, str) or not _PROJECT_ID.fullmatch(self.project_id):
            raise ValueError("project_id must be a canonical lowercase identifier")
        for field in ("operation_type", "actor_id"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string")
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int) or self.schema_version != 1:
            raise ValueError("unsupported operation envelope schema_version")
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 1:
            raise ValueError("revision must be a positive integer")
        for field in ("created_at", "updated_at"):
            value = getattr(self, field)
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{field} must be timezone-aware")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        if not isinstance(self.status, OperationStatus):
            raise ValueError("status must be an OperationStatus")
        if not isinstance(self.evidence_references, tuple) or any(
            not isinstance(item, str) or not item.strip() for item in self.evidence_references
        ):
            raise ValueError("evidence_references must be a tuple of non-empty strings")
        if len(set(self.evidence_references)) != len(self.evidence_references):
            raise ValueError("evidence references must be unique")
        if self.operation_type == "lifecycle":
            if not isinstance(self.lifecycle_evidence, LifecycleOperationEvidence):
                raise ValueError("lifecycle operation envelopes require typed lifecycle_evidence")
            if (
                self.lifecycle_evidence.operation_id != self.operation_id
                or self.lifecycle_evidence.project_id != self.project_id
            ):
                raise ValueError("lifecycle evidence identity must match its operation envelope")
            if (
                self.lifecycle_evidence.transition == "trash_to_permanently_deleted"
                and (
                    self.lifecycle_evidence.approval is None
                    or self.lifecycle_evidence.approval.decision.value != "approved"
                )
            ):
                raise ValueError("lifecycle permanent deletion envelopes require approved creator evidence")
            if self.status in {
                OperationStatus.REMOTE_VERIFIED,
                OperationStatus.REGISTRY_COMMITTED,
                OperationStatus.AUDIT_COMMITTED,
            }:
                expected = (
                    {"original": {"absent_verified"}, "preview": {"absent_verified", "intentionally_absent"}}
                    if self.lifecycle_evidence.transition == "trash_to_permanently_deleted"
                    else {"original": {"present_verified"}, "preview": {"present_verified", "intentionally_absent"}}
                )
                for item in self.lifecycle_evidence.objects:
                    if item.result not in expected[item.role]:
                        raise ValueError("verified/committed lifecycle checkpoint requires complete original/preview evidence")
            if (
                self.status is not OperationStatus.PREPARED
                and self.lifecycle_evidence.transition == "trash_to_permanently_deleted"
                and (
                    self.lifecycle_evidence.approval is None
                    or self.lifecycle_evidence.approval.decision.value != "approved"
                )
            ):
                raise ValueError("remote lifecycle checkpoints require approved creator evidence")
        elif self.lifecycle_evidence is not None:
            raise ValueError("lifecycle_evidence is only valid on lifecycle operation envelopes")

    def advance(
        self, target: OperationStatus, *, at: datetime, evidence_reference: str
    ) -> "OperationEnvelope":
        if self.status is OperationStatus.RECONCILIATION_REQUIRED:
            raise ValueError("use reconcile() to leave reconciliation-required state")
        if self.status not in _ORDER or target not in _ORDER:
            raise ValueError("unsupported operation status transition")
        if _ORDER.index(target) != _ORDER.index(self.status) + 1:
            raise ValueError("operation envelope must advance exactly one checkpoint")
        return self._next(target, at=at, evidence_reference=evidence_reference)

    def require_reconciliation(self, *, at: datetime, evidence_reference: str) -> "OperationEnvelope":
        if self.status in {OperationStatus.AUDIT_COMMITTED, OperationStatus.RECONCILIATION_REQUIRED}:
            raise ValueError("completed or already flagged operations cannot be flagged again")
        return self._next(
            OperationStatus.RECONCILIATION_REQUIRED, at=at,
            evidence_reference=evidence_reference,
        )

    def reconcile(
        self, target: OperationStatus, *, at: datetime, evidence_reference: str
    ) -> "OperationEnvelope":
        if self.status is not OperationStatus.RECONCILIATION_REQUIRED:
            raise ValueError("only reconciliation-required operations can be reconciled")
        if target not in _ORDER:
            raise ValueError("reconciliation target must be a verified checkpoint")
        if _ORDER.index(target) < 0:
            raise ValueError("invalid reconciliation target")
        return self._next(target, at=at, evidence_reference=evidence_reference)

    def _next(
        self, target: OperationStatus, *, at: datetime, evidence_reference: str
    ) -> "OperationEnvelope":
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("checkpoint timestamp must be timezone-aware")
        if at < self.updated_at:
            raise ValueError("checkpoint timestamp cannot move backwards")
        if not isinstance(evidence_reference, str) or not evidence_reference.strip():
            raise ValueError("each checkpoint requires an evidence reference")
        if evidence_reference in self.evidence_references:
            raise ValueError("checkpoint evidence reference must be new")
        from dataclasses import replace
        return replace(
            self, status=target, updated_at=at, revision=self.revision + 1,
            evidence_references=self.evidence_references + (evidence_reference,),
        )

    def with_lifecycle_evidence(
        self, evidence: LifecycleOperationEvidence, *, at: datetime, evidence_reference: str
    ) -> "OperationEnvelope":
        if self.operation_type != "lifecycle":
            raise ValueError("only lifecycle envelopes can update lifecycle evidence")
        if evidence.operation_id != self.operation_id or evidence.project_id != self.project_id:
            raise ValueError("lifecycle evidence identity must match operation envelope")
        if self.status in {OperationStatus.AUDIT_COMMITTED, OperationStatus.RECONCILIATION_REQUIRED}:
            raise ValueError("terminal or reconciliation-required envelope evidence cannot be changed")
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None or at < self.updated_at:
            raise ValueError("evidence timestamp must be timezone-aware and monotonic")
        if not isinstance(evidence_reference, str) or not evidence_reference.strip():
            raise ValueError("evidence update requires a reference")
        if evidence_reference in self.evidence_references:
            raise ValueError("evidence reference must be new")
        from dataclasses import replace
        return replace(
            self, lifecycle_evidence=evidence, updated_at=at,
            revision=self.revision + 1,
            evidence_references=self.evidence_references + (evidence_reference,),
        )

    def to_dict(self) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version, "operation_id": self.operation_id,
            "project_id": self.project_id, "operation_type": self.operation_type,
            "actor_id": self.actor_id, "created_at": self.created_at.astimezone(timezone.utc).isoformat(),
            "updated_at": self.updated_at.astimezone(timezone.utc).isoformat(),
            "status": self.status.value, "revision": self.revision,
            "evidence_references": list(self.evidence_references),
        }
        if self.lifecycle_evidence is not None:
            value["lifecycle_evidence"] = self.lifecycle_evidence.to_dict()
        return value

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> "OperationEnvelope":
        try:
            value = json.loads(raw)
            expected = {
                "schema_version", "operation_id", "project_id", "operation_type",
                "actor_id", "created_at", "updated_at", "status", "revision",
                "evidence_references",
            }
            optional = {"lifecycle_evidence"}
            if not isinstance(value, dict) or not expected.issubset(value) or set(value) - expected - optional:
                raise ValueError("operation envelope fields mismatch")
            if "lifecycle_evidence" in value and not isinstance(value["lifecycle_evidence"], dict):
                raise ValueError("lifecycle_evidence must be an object when present")
            if not isinstance(value["evidence_references"], list):
                raise ValueError("evidence_references must be an array")
            created = datetime.fromisoformat(value["created_at"].replace("Z", "+00:00"))
            updated = datetime.fromisoformat(value["updated_at"].replace("Z", "+00:00"))
            return cls(
                operation_id=value["operation_id"], project_id=value["project_id"],
                operation_type=value["operation_type"], actor_id=value["actor_id"],
                created_at=created, updated_at=updated,
                status=OperationStatus(value["status"]), revision=value["revision"],
                evidence_references=tuple(value["evidence_references"]),
                lifecycle_evidence=(
                    LifecycleOperationEvidence.from_dict(value["lifecycle_evidence"])
                    if isinstance(value.get("lifecycle_evidence"), dict) else None
                ),
                schema_version=value["schema_version"],
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError("invalid operation envelope JSON") from exc


@dataclass(frozen=True, slots=True)
class StoredOperationEnvelope:
    envelope: OperationEnvelope
    blob_sha: str


class GitHubContentsOperationEnvelopeStore:
    """CAS-backed operation envelope store using GitHub Contents API."""

    def __init__(
        self, *, owner: str, repository: str, branch: str,
        transport: ContentsTransport, root: str = "operations/envelopes",
    ) -> None:
        for name, value in (("owner", owner), ("repository", repository), ("branch", branch), ("root", root)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if root.startswith("/") or "\\" in root or any(part in {"", ".", ".."} for part in root.split("/")):
            raise ValueError("root must be a safe repository-relative POSIX path")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide request(method, url, json=...)")
        self.owner, self.repository, self.branch = owner, repository, branch
        self.transport, self.root = transport, root

    def _url(self, operation_id: str) -> str:
        if not isinstance(operation_id, str) or not _SAFE_ID.fullmatch(operation_id):
            raise ValueError("operation_id must be an 8-128 character safe identifier")
        path = f"{self.root}/{operation_id}.json"
        return (
            f"https://api.github.com/repos/{quote(self.owner, safe='')}/"
            f"{quote(self.repository, safe='')}/contents/{quote(path, safe='/')}"
        )

    def load(self, operation_id: str) -> StoredOperationEnvelope | None:
        url = self._url(operation_id)
        try:
            response = self.transport.request("GET", f"{url}?ref={quote(self.branch, safe='')}")
        except ContentsHTTPError as exc:
            if exc.status_code == 404:
                return None
            raise RegistrationRemoteError("operation envelope read failed") from exc
        except Exception as exc:
            raise RegistrationRemoteError("operation envelope read failed") from exc
        try:
            if response.get("encoding") != "base64":
                raise ValueError("expected base64 content")
            raw = base64.b64decode("".join(response["content"].split()), validate=True)
            envelope = OperationEnvelope.from_json(raw.decode("utf-8"))
            sha = response["sha"]
            if envelope.operation_id != operation_id or not isinstance(sha, str) or not sha:
                raise ValueError("operation identity or blob SHA mismatch")
            return StoredOperationEnvelope(envelope, sha)
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise RegistrationContentError("stored operation envelope is invalid") from exc

    def create(self, envelope: OperationEnvelope, *, message: str) -> StoredOperationEnvelope:
        if not isinstance(envelope, OperationEnvelope) or envelope.revision != 1 or envelope.status is not OperationStatus.PREPARED:
            raise ValueError("new operation envelopes must start at revision 1 in prepared state")
        return self._write(envelope, message=message, expected_sha=None)

    def update(
        self, envelope: OperationEnvelope, *, expected_sha: str, message: str
    ) -> StoredOperationEnvelope:
        if not isinstance(envelope, OperationEnvelope):
            raise ValueError("envelope must be an OperationEnvelope")
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            raise ValueError("expected_sha is required for compare-and-swap updates")
        return self._write(envelope, message=message, expected_sha=expected_sha)

    def _write(
        self, envelope: OperationEnvelope, *, message: str, expected_sha: str | None
    ) -> StoredOperationEnvelope:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty commit message")
        url = self._url(envelope.operation_id)
        payload = {
            "message": message,
            "content": base64.b64encode(envelope.to_json().encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if expected_sha is not None:
            payload["sha"] = expected_sha
        try:
            response = self.transport.request("PUT", url, json=payload)
            sha = response["content"]["sha"]
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing stored blob SHA")
            return StoredOperationEnvelope(envelope, sha)
        except ContentsHTTPError as exc:
            if exc.status_code in {409, 412}:
                raise RegistrationConflictError("operation envelope changed; reload before updating") from exc
            if expected_sha is None and exc.status_code not in {409, 422}:
                raise RegistrationRemoteError("operation envelope create failed") from exc
        except Exception:
            # The remote may have committed before the transport failed.
            pass
        latest = self.load(envelope.operation_id)
        if latest is None:
            raise RegistrationRemoteError("operation envelope write outcome is uncertain")
        if latest.envelope.to_json() != envelope.to_json():
            if expected_sha is None:
                raise RegistrationConflictError("operation ID already exists with different content")
            raise RegistrationConflictError("operation envelope changed during an uncertain write")
        return latest
