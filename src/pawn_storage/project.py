"""Validated project registration models for the reusable storage engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .quota import QuotaPolicy


_SCHEMA_VERSION = 1
_PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")
_PROJECT_CODE = re.compile(r"^[a-z0-9]+$")
_REPOSITORY_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
_PURPOSE_CODE = re.compile(r"^[a-z]{2}$")
_FILE_TYPE_CODE = re.compile(r"^[a-z]{3}$")
_BRANCH_FORBIDDEN = re.compile(r"[\s~^:?*\\\[\x00-\x1f]")
_HEX_OR_DOT = re.compile(r"(^\.|\.\.|\.$)")


class ProjectStatus(str, Enum):
    """Lifecycle state of a registered project."""

    ACTIVE = "active"
    SUSPENDED = "suspended"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class CreatorIdentity:
    """Stable identity of the project creator in a trusted identity issuer."""

    issuer: str
    subject: str

    def __post_init__(self) -> None:
        if not isinstance(self.issuer, str) or not self.issuer.strip():
            raise ValueError("creator identity issuer must be a non-empty string")
        if not isinstance(self.subject, str) or not self.subject.strip():
            raise ValueError("creator identity subject must be a non-empty string")


def _aware_datetime(name: str, value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


def _safe_relative_path(value: str) -> None:
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("/")
        or "\\" in value
        or "\x00" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or ":" in value.split("/")[0]
    ):
        raise ValueError("required paths must be safe repository-relative POSIX paths")


def _validate_codes(name: str, values: tuple[str, ...], pattern: re.Pattern[str]) -> None:
    if not isinstance(values, tuple) or not values:
        raise ValueError(f"{name} must be a non-empty tuple")
    if any(not isinstance(value, str) or pattern.fullmatch(value) is None for value in values):
        raise ValueError(f"{name} contains an invalid code")
    if len(set(values)) != len(values):
        raise ValueError(f"{name} must not contain duplicate codes")


@dataclass(frozen=True, slots=True)
class ProjectRegistration:
    """Immutable, side-effect-free configuration for one registered project."""

    project_id: str
    project_code: str
    repository_owner: str
    repository_name: str
    default_branch: str
    required_paths: tuple[str, ...]
    quota_policy: QuotaPolicy
    timezone: str
    allowed_purpose_codes: tuple[str, ...]
    allowed_file_type_codes: tuple[str, ...]
    status: ProjectStatus
    created_at: datetime
    updated_at: datetime
    creator_identity: CreatorIdentity | None = None
    schema_version: int = _SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != _SCHEMA_VERSION
        ):
            raise ValueError(f"unsupported project registration schema_version: {self.schema_version}")
        if not isinstance(self.project_id, str) or _PROJECT_ID.fullmatch(self.project_id) is None:
            raise ValueError("project_id must be a lowercase stable identifier (2-63 characters)")
        if not isinstance(self.project_code, str) or _PROJECT_CODE.fullmatch(self.project_code) is None:
            raise ValueError("project_code must contain lowercase ASCII letters or digits")
        for name, value in (
            ("repository_owner", self.repository_owner),
            ("repository_name", self.repository_name),
        ):
            if not isinstance(value, str) or _REPOSITORY_PART.fullmatch(value) is None:
                raise ValueError(f"{name} must be a valid GitHub repository name component")
            if value in {".", ".."}:
                raise ValueError(f"{name} is invalid")
        if (
            not isinstance(self.default_branch, str)
            or not self.default_branch
            or self.default_branch.startswith("/")
            or self.default_branch.endswith("/")
            or self.default_branch.endswith(".")
            or self.default_branch.endswith(".lock")
            or "//" in self.default_branch
            or "@{" in self.default_branch
            or _BRANCH_FORBIDDEN.search(self.default_branch) is not None
            or _HEX_OR_DOT.search(self.default_branch) is not None
        ):
            raise ValueError("default_branch is not a safe Git branch name")
        if not isinstance(self.required_paths, tuple) or not self.required_paths:
            raise ValueError("required_paths must be a non-empty tuple")
        for path in self.required_paths:
            _safe_relative_path(path)
        if len(set(self.required_paths)) != len(self.required_paths):
            raise ValueError("required_paths must not contain duplicates")
        if not isinstance(self.quota_policy, QuotaPolicy):
            raise ValueError("quota_policy must be a QuotaPolicy")
        if not isinstance(self.timezone, str) or not self.timezone:
            raise ValueError("timezone must be a valid IANA timezone name")
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA timezone: {self.timezone}") from exc
        _validate_codes("allowed_purpose_codes", self.allowed_purpose_codes, _PURPOSE_CODE)
        _validate_codes("allowed_file_type_codes", self.allowed_file_type_codes, _FILE_TYPE_CODE)
        if not isinstance(self.status, ProjectStatus):
            raise ValueError("status must be a ProjectStatus")
        _aware_datetime("created_at", self.created_at)
        _aware_datetime("updated_at", self.updated_at)
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot be earlier than created_at")
        if self.creator_identity is not None and not isinstance(self.creator_identity, CreatorIdentity):
            raise ValueError("creator_identity must be CreatorIdentity or None")

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-compatible mapping with stable field names."""
        value: dict[str, object] = {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "project_code": self.project_code,
            "repository_owner": self.repository_owner,
            "repository_name": self.repository_name,
            "default_branch": self.default_branch,
            "required_paths": list(self.required_paths),
            "quota_policy": {
                "hard_limit_bytes": self.quota_policy.hard_limit_bytes,
                "warning_thresholds_bytes": list(self.quota_policy.warning_thresholds_bytes),
            },
            "timezone": self.timezone,
            "allowed_purpose_codes": list(self.allowed_purpose_codes),
            "allowed_file_type_codes": list(self.allowed_file_type_codes),
            "status": self.status.value,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }
        if self.creator_identity is not None:
            value["creator_identity"] = {
                "issuer": self.creator_identity.issuer,
                "subject": self.creator_identity.subject,
            }
        return value

    def to_json(self) -> str:
        """Serialize deterministically as compact, sorted-key JSON."""
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "ProjectRegistration":
        """Strictly deserialize a schema-version-1 project registration."""
        expected = {
            "schema_version", "project_id", "project_code", "repository_owner",
            "repository_name", "default_branch", "required_paths", "quota_policy",
            "timezone", "allowed_purpose_codes", "allowed_file_type_codes",
            "status", "created_at", "updated_at",
        }
        if not isinstance(value, dict):
            raise ValueError("project registration must be a JSON object")
        optional = {"creator_identity"}
        if not expected.issubset(value) or set(value) - expected - optional:
            missing, extra = expected - set(value), set(value) - expected - optional
            raise ValueError(
                f"project registration fields mismatch; missing={sorted(missing)}, extra={sorted(extra)}"
            )
        version = value["schema_version"]
        if isinstance(version, bool) or not isinstance(version, int) or version != _SCHEMA_VERSION:
            raise ValueError(f"unsupported project registration schema_version: {version}")
        try:
            quota = value["quota_policy"]
            if not isinstance(quota, dict) or set(quota) != {
                "hard_limit_bytes", "warning_thresholds_bytes"
            }:
                raise ValueError("quota_policy fields mismatch")
            thresholds = quota["warning_thresholds_bytes"]
            if not isinstance(thresholds, list) or len(thresholds) != 2:
                raise ValueError("warning_thresholds_bytes must contain exactly two integers")
            paths = value["required_paths"]
            purposes = value["allowed_purpose_codes"]
            file_types = value["allowed_file_type_codes"]
            if not isinstance(paths, list) or not isinstance(purposes, list) or not isinstance(file_types, list):
                raise ValueError("required paths and enabled code catalogues must be arrays")
            if not all(isinstance(item, str) for item in paths + purposes + file_types):
                raise ValueError("path and code catalogue entries must be strings")
            if isinstance(quota["hard_limit_bytes"], bool) or not isinstance(quota["hard_limit_bytes"], int):
                raise ValueError("hard_limit_bytes must be an integer")
            if any(isinstance(item, bool) or not isinstance(item, int) for item in thresholds):
                raise ValueError("warning thresholds must be integers")
            return cls(
                project_id=value["project_id"],
                project_code=value["project_code"],
                repository_owner=value["repository_owner"],
                repository_name=value["repository_name"],
                default_branch=value["default_branch"],
                required_paths=tuple(paths),
                quota_policy=QuotaPolicy(
                    hard_limit_bytes=quota["hard_limit_bytes"],
                    warning_thresholds_bytes=tuple(thresholds),
                ),
                timezone=value["timezone"],
                allowed_purpose_codes=tuple(purposes),
                allowed_file_type_codes=tuple(file_types),
                status=ProjectStatus(value["status"]),
                created_at=datetime.fromisoformat(value["created_at"]),
                updated_at=datetime.fromisoformat(value["updated_at"]),
                creator_identity=(
                    CreatorIdentity(**value["creator_identity"])
                    if value.get("creator_identity") is not None else None
                ),
                schema_version=version,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid project registration: {exc}") from exc

    @classmethod
    def from_json(cls, value: str) -> "ProjectRegistration":
        """Parse JSON text and validate the complete registration."""
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("project registration must contain valid JSON") from exc
        return cls.from_dict(decoded)
