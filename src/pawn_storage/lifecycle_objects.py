"""Idempotent, hash-verified lifecycle moves and deletes for binary objects."""

from __future__ import annotations

from datetime import datetime
import hashlib
import re
from typing import Protocol

from .binary_store import (
    BinaryObjectAbsenceEvidence, BinaryObjectAlreadyExistsError,
    BinaryObjectEvidence, BinaryObjectNotFoundError, BinaryObjectStoreError,
)
from .lifecycle_evidence import LifecycleObjectEvidence


_SAFE_OPERATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class LifecycleObjectExecutionError(RuntimeError):
    """A lifecycle binary operation could not be completed and verified."""


class BinaryObjectBackend(Protocol):
    provider_id: str

    def inspect(self, path: str) -> BinaryObjectEvidence: ...
    def read(self, path: str) -> bytes: ...
    def create(self, path: str, content: bytes, *, message: str) -> BinaryObjectEvidence: ...
    def delete(self, path: str, *, expected_sha256: str, message: str) -> BinaryObjectEvidence: ...
    def verify_absent(
        self, path: str, *, role: str, verified_at: datetime | None = None
    ) -> BinaryObjectAbsenceEvidence: ...


class LifecycleObjectExecutor:
    """Copy/verify/delete moves and verified deletes for one original or preview."""

    def __init__(self, backend: BinaryObjectBackend) -> None:
        required = ("inspect", "read", "create", "delete", "verify_absent")
        if backend is None or any(not callable(getattr(backend, name, None)) for name in required):
            raise ValueError("backend does not implement the required binary object operations")
        if not isinstance(getattr(backend, "provider_id", None), str):
            raise ValueError("backend must expose a stable provider_id")
        self.backend = backend

    @staticmethod
    def _validate(
        role: str, operation_id: str, expected_size: int, expected_sha256: str,
        at: datetime,
    ) -> None:
        if role not in {"original", "preview"}:
            raise ValueError("role must be original or preview")
        if not isinstance(operation_id, str) or not _SAFE_OPERATION_ID.fullmatch(operation_id):
            raise ValueError("operation_id must be an 8-128 character safe identifier")
        if isinstance(expected_size, bool) or not isinstance(expected_size, int) or expected_size < 0:
            raise ValueError("expected_size must be a non-negative integer")
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
            raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("at must be timezone-aware")

    def _inspect_optional(self, path: str) -> BinaryObjectEvidence | None:
        try:
            return self.backend.inspect(path)
        except BinaryObjectNotFoundError:
            return None

    @staticmethod
    def _assert_matches(
        evidence: BinaryObjectEvidence, *, expected_size: int, expected_sha256: str, path: str
    ) -> None:
        if evidence.size_bytes != expected_size or evidence.sha256 != expected_sha256:
            raise LifecycleObjectExecutionError(
                f"remote object at {path} does not match registered size/SHA-256"
            )

    def move(
        self,
        *,
        role: str,
        source_path: str,
        destination_path: str,
        expected_size: int,
        expected_sha256: str,
        operation_id: str,
        at: datetime,
    ) -> LifecycleObjectEvidence:
        self._validate(role, operation_id, expected_size, expected_sha256, at)
        if not isinstance(source_path, str) or not source_path.strip():
            raise ValueError("source_path is required")
        if not isinstance(destination_path, str) or not destination_path.strip():
            raise ValueError("destination_path is required")
        if source_path == destination_path:
            raise ValueError("lifecycle move source and destination must differ")

        source = self._inspect_optional(source_path)
        destination = self._inspect_optional(destination_path)
        if source is not None:
            self._assert_matches(source, expected_size=expected_size, expected_sha256=expected_sha256, path=source_path)
        if destination is not None:
            self._assert_matches(
                destination, expected_size=expected_size, expected_sha256=expected_sha256, path=destination_path
            )
        if source is None and destination is None:
            raise LifecycleObjectExecutionError(
                "neither source nor destination exists; remote state cannot be reconciled"
            )

        if destination is None:
            assert source is not None
            content = self.backend.read(source_path)
            if len(content) != expected_size or hashlib.sha256(content).hexdigest() != expected_sha256:
                raise LifecycleObjectExecutionError("source bytes do not match registered size/SHA-256")
            try:
                destination = self.backend.create(
                    destination_path, content, message=f"lifecycle {operation_id}: create destination"
                )
            except BinaryObjectAlreadyExistsError:
                destination = self._inspect_optional(destination_path)
                if destination is None:
                    raise LifecycleObjectExecutionError("destination creation conflicted but destination is absent")
            except BinaryObjectStoreError:
                # A transport error may have happened after the provider committed the create.
                destination = self._inspect_optional(destination_path)
                if destination is None:
                    raise
            self._assert_matches(
                destination, expected_size=expected_size, expected_sha256=expected_sha256, path=destination_path
            )

        if source is not None:
            try:
                self.backend.delete(
                    source_path, expected_sha256=expected_sha256,
                    message=f"lifecycle {operation_id}: remove source after verified copy",
                )
            except BinaryObjectStoreError:
                # Do not assume the delete failed or succeeded; exact absence verification decides.
                pass

        absence = self.backend.verify_absent(source_path, role=role, verified_at=at)
        return LifecycleObjectEvidence(
            role=role, result="present_verified", provider_id=self.backend.provider_id,
            object_path=destination_path, source_path=source_path,
            destination_path=destination_path, byte_length=expected_size,
            sha256=expected_sha256,
            verification_method="destination_readback_sha256_and_authenticated_source_absence",
            verified_at=at,
            provider_response_reference=(
                f"destination-blob:{destination.remote_blob_sha};"
                f"source-absence:{absence.provider_response_reference}"
            ),
        )

    def delete(
        self,
        *,
        role: str,
        path: str,
        expected_size: int,
        expected_sha256: str,
        operation_id: str,
        at: datetime,
    ) -> tuple[LifecycleObjectEvidence, BinaryObjectAbsenceEvidence]:
        self._validate(role, operation_id, expected_size, expected_sha256, at)
        if not isinstance(path, str) or not path.strip():
            raise ValueError("path is required")
        existing = self._inspect_optional(path)
        if existing is not None:
            self._assert_matches(existing, expected_size=expected_size, expected_sha256=expected_sha256, path=path)
            try:
                self.backend.delete(
                    path, expected_sha256=expected_sha256,
                    message=f"lifecycle {operation_id}: permanently delete object",
                )
            except BinaryObjectStoreError:
                # A fresh exact-object absence proof, not the delete response, decides the outcome.
                pass
        absence = self.backend.verify_absent(path, role=role, verified_at=at)
        evidence = LifecycleObjectEvidence(
            role=role, result="absent_verified", provider_id=self.backend.provider_id,
            object_path=path, source_path=path, destination_path=None,
            byte_length=expected_size, sha256=expected_sha256,
            verification_method="delete_then_authenticated_exact_object_absence",
            verified_at=at, provider_response_reference=absence.provider_response_reference,
        )
        return evidence, absence
