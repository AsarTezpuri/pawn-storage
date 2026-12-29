"""Append-only, idempotent audit events stored in a project repository."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

from .persistence import ContentsHTTPError, ContentsTransport

_EVENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")
_PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")


@dataclass(frozen=True, slots=True)
class AuditEvent:
    event_id: str
    project_id: str
    event_type: str
    occurred_at: datetime
    actor_id: str
    operation_id: str
    outcome: str
    summary: str
    evidence_references: tuple[str, ...] = ()
    schema_version: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int) or self.schema_version != 1:
            raise ValueError("unsupported audit event schema_version")
        if not isinstance(self.event_id, str) or not _EVENT_ID.fullmatch(self.event_id):
            raise ValueError("event_id must be 8-128 safe identifier characters")
        if not isinstance(self.project_id, str) or not _PROJECT_ID.fullmatch(self.project_id):
            raise ValueError("project_id must be a canonical project identifier")
        for name, value in (
            ("event_type", self.event_type), ("actor_id", self.actor_id),
            ("operation_id", self.operation_id), ("outcome", self.outcome),
            ("summary", self.summary),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.occurred_at, datetime) or self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        if not isinstance(self.evidence_references, tuple) or any(
            not isinstance(item, str) or not item.strip() for item in self.evidence_references
        ):
            raise ValueError("evidence_references must be a tuple of non-empty strings")
        if len(set(self.evidence_references)) != len(self.evidence_references):
            raise ValueError("evidence_references must not contain duplicates")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "event_id": self.event_id,
            "project_id": self.project_id,
            "event_type": self.event_type,
            "occurred_at": self.occurred_at.astimezone(timezone.utc).isoformat(),
            "actor_id": self.actor_id,
            "operation_id": self.operation_id,
            "outcome": self.outcome,
            "summary": self.summary,
            "evidence_references": list(self.evidence_references),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class StoredAuditEvent:
    event: AuditEvent
    blob_sha: str


class AuditEventConflictError(Exception):
    """The event ID already exists with different content."""


class AuditEventStoreError(Exception):
    """An audit event could not be durably written or verified."""


class GitHubContentsAuditEventStore:
    """Create one immutable event file; retries are safe only for identical events."""

    def __init__(
        self, *, owner: str, repository: str, branch: str,
        transport: ContentsTransport, root: str = "audit",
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

    def event_path(self, event: AuditEvent) -> str:
        stamp = event.occurred_at.astimezone(timezone.utc)
        return f"{self.root}/{stamp:%Y/%m}/{event.event_id}.json"

    def _read_existing(self, url: str, event: AuditEvent) -> StoredAuditEvent:
        try:
            response = self.transport.request("GET", f"{url}?ref={quote(self.branch, safe='')}")
            encoded = response["content"]
            existing = json.loads(
                base64.b64decode("".join(encoded.split()), validate=True).decode("utf-8")
            )
            sha = response["sha"]
        except Exception as exc:
            raise AuditEventStoreError(
                "could not verify the audit event after an uncertain create outcome"
            ) from exc
        if existing != event.to_dict():
            raise AuditEventConflictError(
                "event_id already exists with different immutable content"
            )
        if not isinstance(sha, str) or not sha:
            raise AuditEventStoreError("existing audit event has no blob SHA")
        return StoredAuditEvent(event, sha)

    def append(self, event: AuditEvent, *, message: str = "Append audit event") -> StoredAuditEvent:
        if not isinstance(event, AuditEvent):
            raise ValueError("event must be an AuditEvent")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty commit message")
        path = self.event_path(event)
        url = (
            f"https://api.github.com/repos/{quote(self.owner, safe='')}/"
            f"{quote(self.repository, safe='')}/contents/{quote(path, safe='/')}"
        )
        payload = {
            "message": message,
            "content": base64.b64encode(event.to_json().encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        try:
            response = self.transport.request("PUT", url, json=payload)
            sha = response["content"]["sha"]
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing created blob SHA")
            return StoredAuditEvent(event, sha)
        except ContentsHTTPError as exc:
            if exc.status_code not in {409, 422}:
                return self._read_existing(url, event)
        except Exception:
            # The remote may have committed before the transport failed.
            return self._read_existing(url, event)
        return self._read_existing(url, event)
