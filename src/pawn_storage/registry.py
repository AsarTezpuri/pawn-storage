"""Validated, immutable domain models for authoritative asset registry records."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
import json
from pathlib import PurePosixPath
import re
from typing import Any

from .asset_id import AssetId

_DEPENDENCY_KINDS = {"blocking", "informational", "external"}


_SCHEMA_VERSION = 1
_SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
_MIME_PATTERN = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")
_EXTENSION_PATTERN = re.compile(r"^\.[A-Za-z0-9][A-Za-z0-9._+-]*$")


class AssetStatus(str, Enum):
    ACTIVE = "active"
    TRASH = "trash"
    PERMANENTLY_DELETED = "permanently_deleted"


@dataclass(frozen=True, slots=True)
class AssetScope:
    kind: str
    story_code: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or self.kind not in {"story", "shared"}:
            raise ValueError("scope kind must be 'story' or 'shared'")
        if not isinstance(self.story_code, str) or not self.story_code:
            raise ValueError("scope story_code must be a non-empty string")
        if self.kind == "shared" and self.story_code != "sh":
            raise ValueError("shared scope must use Story Code 'sh'")
        if self.kind == "story" and self.story_code == "sh":
            raise ValueError("story scope cannot use reserved shared code 'sh'")


@dataclass(frozen=True, slots=True)
class DuplicateMetadata:
    exact_group_id: str | None = None
    similarity_review: str = "not_checked"

    def __post_init__(self) -> None:
        if self.exact_group_id is not None and (
            not isinstance(self.exact_group_id, str) or not self.exact_group_id.strip()
        ):
            raise ValueError("exact_group_id must be a non-empty string or None")
        if not isinstance(self.similarity_review, str) or not self.similarity_review.strip():
            raise ValueError("similarity_review must be a non-empty string")


@dataclass(frozen=True, slots=True)
class DependencyReference:
    kind: str
    reference_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or self.kind not in _DEPENDENCY_KINDS:
            raise ValueError("dependency kind must be blocking, informational, or external")
        if not isinstance(self.reference_id, str) or not self.reference_id.strip():
            raise ValueError("dependency reference_id must be a non-empty string")
        if self.kind == "blocking":
            try:
                AssetId.parse(self.reference_id)
            except ValueError as exc:
                raise ValueError("blocking dependency reference_id must be a valid canonical Asset ID") from exc


def _aware_datetime(name: str, value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


def _safe_repository_path(name: str, value: str | None, *, required: bool) -> None:
    if value is None:
        if required:
            raise ValueError(f"{name} is required")
        return
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError(f"{name} must be a safe repository-relative POSIX path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError(f"{name} must not be absolute or contain traversal segments")
    if path.parts and ":" in path.parts[0]:
        raise ValueError(f"{name} must not contain a drive-qualified path")


@dataclass(frozen=True, slots=True)
class AssetRecord:
    asset_id: str
    project_id: str
    scope: AssetScope
    purpose_code: str
    file_type_code: str
    original_filename: str
    stored_filename: str
    mime_type: str
    extension: str
    size_bytes: int
    sha256: str
    uploaded_at: datetime
    upload_date_local: date
    repository_path: str
    status: AssetStatus
    operation_id: str
    created_at: datetime
    updated_at: datetime
    revision: int = 1
    preview_path: str | None = None
    preview_size_bytes: int | None = None
    preview_sha256: str | None = None
    original_created_at: datetime | None = None
    duplicate: DuplicateMetadata = DuplicateMetadata()
    dependencies: tuple[DependencyReference, ...] = ()
    schema_version: int = _SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != _SCHEMA_VERSION
        ):
            raise ValueError(f"unsupported asset record schema_version: {self.schema_version}")
        if not isinstance(self.project_id, str) or not self.project_id.strip():
            raise ValueError("project_id must be a non-empty string")
        if not isinstance(self.scope, AssetScope):
            raise ValueError("scope must be an AssetScope")
        parsed = AssetId.parse(self.asset_id)
        if parsed.story_code != self.scope.story_code:
            raise ValueError("Asset ID Story Code does not match scope")
        if parsed.purpose_code != self.purpose_code:
            raise ValueError("Asset ID purpose code does not match record")
        if parsed.file_type_code != self.file_type_code:
            raise ValueError("Asset ID file type code does not match record")
        if not isinstance(self.upload_date_local, date) or isinstance(self.upload_date_local, datetime):
            raise ValueError("upload_date_local must be a date")
        if (parsed.day, parsed.month) != (self.upload_date_local.day, self.upload_date_local.month):
            raise ValueError("Asset ID DDMM does not match upload_date_local")
        if self.scope.kind == "shared" and parsed.story_code != "sh":
            raise ValueError("shared scope Asset ID must use Story Code 'sh'")
        if self.scope.kind == "story" and parsed.story_code == "sh":
            raise ValueError("story scope Asset ID cannot use reserved shared code 'sh'")

        for name, value in (
            ("original_filename", self.original_filename),
            ("stored_filename", self.stored_filename),
            ("operation_id", self.operation_id),
        ):
            if not isinstance(value, str) or not value.strip() or "/" in value or "\\" in value:
                raise ValueError(f"{name} must be a non-empty filename/identifier without path separators")
        if not isinstance(self.mime_type, str) or not _MIME_PATTERN.fullmatch(self.mime_type):
            raise ValueError("mime_type must be a valid type/subtype value")
        if not isinstance(self.extension, str) or not _EXTENSION_PATTERN.fullmatch(self.extension):
            raise ValueError("extension must start with a dot and contain a valid suffix")
        if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int) or self.size_bytes < 0:
            raise ValueError("size_bytes must be a non-negative integer")
        if not isinstance(self.sha256, str) or not _SHA256_PATTERN.fullmatch(self.sha256):
            raise ValueError("sha256 must contain exactly 64 hexadecimal characters")
        object.__setattr__(self, "sha256", self.sha256.lower())

        _aware_datetime("uploaded_at", self.uploaded_at)
        _aware_datetime("created_at", self.created_at)
        _aware_datetime("updated_at", self.updated_at)
        if self.original_created_at is not None:
            _aware_datetime("original_created_at", self.original_created_at)
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot be earlier than created_at")
        if not isinstance(self.status, AssetStatus):
            raise ValueError("status must be an AssetStatus")
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 1:
            raise ValueError("revision must be a positive integer")
        _safe_repository_path("repository_path", self.repository_path, required=True)
        _safe_repository_path("preview_path", self.preview_path, required=False)
        if self.preview_path is None and (
            self.preview_size_bytes is not None or self.preview_sha256 is not None
        ):
            raise ValueError("preview size and SHA-256 must be None when preview_path is absent")
        if self.preview_path is not None:
            if (
                isinstance(self.preview_size_bytes, bool) or not isinstance(self.preview_size_bytes, int)
                or self.preview_size_bytes < 0
            ):
                raise ValueError("preview_size_bytes must be a non-negative integer when preview_path is present")
            if not isinstance(self.preview_sha256, str) or not _SHA256_PATTERN.fullmatch(self.preview_sha256):
                raise ValueError("preview_sha256 must be a 64-character SHA-256 digest when preview_path is present")
            object.__setattr__(self, "preview_sha256", self.preview_sha256.lower())
        if not isinstance(self.duplicate, DuplicateMetadata):
            raise ValueError("duplicate must be DuplicateMetadata")
        if not isinstance(self.dependencies, tuple) or any(
            not isinstance(item, DependencyReference) for item in self.dependencies
        ):
            raise ValueError("dependencies must be a tuple of DependencyReference values")
        if len(set(self.dependencies)) != len(self.dependencies):
            raise ValueError("dependencies must not contain duplicates")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible mapping with stable field names."""
        return {
            "schema_version": self.schema_version,
            "asset_id": self.asset_id,
            "project_id": self.project_id,
            "scope": {"kind": self.scope.kind, "story_code": self.scope.story_code},
            "purpose_code": self.purpose_code,
            "file_type_code": self.file_type_code,
            "original_filename": self.original_filename,
            "stored_filename": self.stored_filename,
            "mime_type": self.mime_type,
            "extension": self.extension,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "uploaded_at": self.uploaded_at.isoformat(),
            "upload_date_local": self.upload_date_local.isoformat(),
            "original_created_at": (
                self.original_created_at.isoformat() if self.original_created_at else None
            ),
            "repository_path": self.repository_path,
            "preview_path": self.preview_path,
            "preview_size_bytes": self.preview_size_bytes,
            "preview_sha256": self.preview_sha256,
            "status": self.status.value,
            "duplicate": {
                "exact_group_id": self.duplicate.exact_group_id,
                "similarity_review": self.duplicate.similarity_review,
            },
            "dependencies": [
                {"kind": item.kind, "reference_id": item.reference_id}
                for item in self.dependencies
            ],
            "operation_id": self.operation_id,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "revision": self.revision,
        }

    def to_json(self) -> str:
        """Serialize deterministically as compact, sorted-key UTF-8 JSON text."""
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AssetRecord":
        """Strictly deserialize a version-1 registry record."""
        if not isinstance(value, dict):
            raise ValueError("asset record must be a JSON object")
        expected = {
            "schema_version", "asset_id", "project_id", "scope", "purpose_code",
            "file_type_code", "original_filename", "stored_filename", "mime_type",
            "extension", "size_bytes", "sha256", "uploaded_at", "upload_date_local",
            "original_created_at", "repository_path", "preview_path", "preview_size_bytes", "preview_sha256", "status",
            "duplicate", "dependencies", "operation_id", "created_at", "updated_at",
            "revision",
        }
        if set(value) != expected:
            missing, extra = expected - set(value), set(value) - expected
            raise ValueError(f"asset record fields mismatch; missing={sorted(missing)}, extra={sorted(extra)}")
        if (
            isinstance(value["schema_version"], bool)
            or not isinstance(value["schema_version"], int)
            or value["schema_version"] != _SCHEMA_VERSION
        ):
            raise ValueError(f"unsupported asset record schema_version: {value['schema_version']}")
        try:
            scope_data = value["scope"]
            duplicate_data = value["duplicate"]
            if set(scope_data) != {"kind", "story_code"}:
                raise ValueError("scope fields mismatch")
            if set(duplicate_data) != {"exact_group_id", "similarity_review"}:
                raise ValueError("duplicate fields mismatch")
            dependencies = tuple(
                DependencyReference(**item) for item in value["dependencies"]
            )
            if any(set(item) != {"kind", "reference_id"} for item in value["dependencies"]):
                raise ValueError("dependency fields mismatch")
            return cls(
                asset_id=value["asset_id"],
                project_id=value["project_id"],
                scope=AssetScope(**scope_data),
                purpose_code=value["purpose_code"],
                file_type_code=value["file_type_code"],
                original_filename=value["original_filename"],
                stored_filename=value["stored_filename"],
                mime_type=value["mime_type"],
                extension=value["extension"],
                size_bytes=value["size_bytes"],
                sha256=value["sha256"],
                uploaded_at=datetime.fromisoformat(value["uploaded_at"]),
                upload_date_local=date.fromisoformat(value["upload_date_local"]),
                repository_path=value["repository_path"],
                status=AssetStatus(value["status"]),
                operation_id=value["operation_id"],
                created_at=datetime.fromisoformat(value["created_at"]),
                updated_at=datetime.fromisoformat(value["updated_at"]),
                revision=value["revision"],
                preview_path=value["preview_path"],
                preview_size_bytes=value["preview_size_bytes"],
                preview_sha256=value["preview_sha256"],
                original_created_at=(
                    datetime.fromisoformat(value["original_created_at"])
                    if value["original_created_at"] is not None else None
                ),
                duplicate=DuplicateMetadata(**duplicate_data),
                dependencies=dependencies,
                schema_version=value["schema_version"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid asset record: {exc}") from exc

    @classmethod
    def from_json(cls, value: str) -> "AssetRecord":
        """Parse JSON text and validate the complete record."""
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("asset record must contain valid JSON") from exc
        return cls.from_dict(decoded)
