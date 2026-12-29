"""GitHub Contents API persistence for project registrations.

The caller supplies an authenticated transport. This module never manages credentials.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Mapping, Protocol
from urllib.parse import quote

from .project import ProjectRegistration


class ContentsTransport(Protocol):
    """Minimal injected HTTP transport returning decoded JSON mappings."""

    def request(
        self, method: str, url: str, *, json: Mapping[str, object] | None = None
    ) -> Mapping[str, object]:
        """Perform an authenticated request and raise ContentsHTTPError on HTTP errors."""


class ContentsHTTPError(Exception):
    """HTTP failure raised by an injected transport."""

    def __init__(
        self, status_code: int, message: str = "", *, request_id: str | None = None
    ) -> None:
        self.status_code = status_code
        self.request_id = request_id
        super().__init__(message or f"GitHub Contents API returned HTTP {status_code}")


class RegistrationStoreError(Exception):
    """Base class for registration persistence failures."""


class RegistrationNotFoundError(RegistrationStoreError):
    """The requested registration does not exist."""


class RegistrationAlreadyExistsError(RegistrationStoreError):
    """Creation was attempted for an existing registration."""


class RegistrationConflictError(RegistrationStoreError):
    """The remote file changed since it was read."""


class RegistrationPermissionError(RegistrationStoreError):
    """The authenticated transport lacks repository permission."""


class RegistrationRateLimitError(RegistrationStoreError):
    """GitHub rejected the request due to rate limiting."""


class RegistrationRemoteError(RegistrationStoreError):
    """An unexpected remote or transport failure occurred."""


class RegistrationContentError(RegistrationStoreError):
    """The remote registration content is malformed or unsupported."""


@dataclass(frozen=True, slots=True)
class StoredProjectRegistration:
    registration: ProjectRegistration
    blob_sha: str


class GitHubContentsRegistrationStore:
    """Persist one registration JSON file using GitHub's Contents API.

    Create and update are deliberately separate. Updates require the blob SHA
    returned by load(), allowing GitHub to reject stale writes.
    """

    def __init__(
        self,
        *,
        owner: str,
        repository: str,
        path: str,
        branch: str,
        transport: ContentsTransport,
    ) -> None:
        for name, value in (
            ("owner", owner), ("repository", repository), ("branch", branch)
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if (
            not isinstance(path, str) or not path or path.startswith("/")
            or "\\" in path or any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            raise ValueError("path must be a safe repository-relative POSIX path")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide request(method, url, json=...)")
        self.owner = owner
        self.repository = repository
        self.path = path
        self.branch = branch
        self.transport = transport
        self._url = (
            f"https://api.github.com/repos/{quote(owner, safe='')}/"
            f"{quote(repository, safe='')}/contents/{quote(path, safe='/')}"
        )

    def load(self) -> StoredProjectRegistration | None:
        """Load and validate the remote registration; return None when absent."""
        try:
            response = self.transport.request(
                "GET", f"{self._url}?ref={quote(self.branch, safe='')}"
            )
        except ContentsHTTPError as exc:
            if exc.status_code == 404:
                return None
            self._raise_mapped(exc)
        except Exception as exc:
            raise RegistrationRemoteError("registration read failed") from exc

        try:
            encoded = response["content"]
            encoding = response["encoding"]
            sha = response["sha"]
            if encoding != "base64" or not isinstance(encoded, str):
                raise ValueError("expected base64 file content")
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing blob SHA")
            raw = base64.b64decode("".join(encoded.split()), validate=True)
            document = raw.decode("utf-8")
            registration = ProjectRegistration.from_json(document)
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise RegistrationContentError("remote project registration is invalid") from exc
        return StoredProjectRegistration(registration=registration, blob_sha=sha)

    def create(self, registration: ProjectRegistration, *, message: str) -> str:
        """Create the registration file; never overwrite an existing file."""
        return self._write(registration, message=message, expected_sha=None)

    def update(
        self,
        registration: ProjectRegistration,
        *,
        expected_sha: str,
        message: str,
    ) -> str:
        """Update only when expected_sha still matches the remote file."""
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            raise ValueError("expected_sha is required for updates")
        return self._write(registration, message=message, expected_sha=expected_sha)

    def _write(
        self,
        registration: ProjectRegistration,
        *,
        message: str,
        expected_sha: str | None,
    ) -> str:
        if not isinstance(registration, ProjectRegistration):
            raise ValueError("registration must be a ProjectRegistration")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty commit message")
        payload: dict[str, object] = {
            "message": message,
            "content": base64.b64encode(registration.to_json().encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if expected_sha is not None:
            payload["sha"] = expected_sha
        try:
            response = self.transport.request("PUT", self._url, json=payload)
        except ContentsHTTPError as exc:
            if expected_sha is None and exc.status_code in {409, 422}:
                raise RegistrationAlreadyExistsError(
                    "registration already exists; load it before updating"
                ) from exc
            self._raise_mapped(exc)
        except Exception as exc:
            raise RegistrationRemoteError("registration write failed") from exc

        try:
            content = response["content"]
            sha = content["sha"]  # type: ignore[index]
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing returned blob SHA")
            return sha
        except (KeyError, TypeError, ValueError) as exc:
            raise RegistrationContentError("GitHub response omitted the new blob SHA") from exc

    @staticmethod
    def _raise_mapped(exc: ContentsHTTPError) -> None:
        if exc.status_code in {409, 412}:
            raise RegistrationConflictError("registration changed; reload before updating") from exc
        if exc.status_code in {401, 403}:
            raise RegistrationPermissionError("repository access was denied") from exc
        if exc.status_code == 429:
            raise RegistrationRateLimitError("GitHub rate limit reached") from exc
        raise RegistrationRemoteError(
            f"GitHub Contents API request failed with HTTP {exc.status_code}"
        ) from exc


@dataclass(frozen=True, slots=True)
class StoredAssetRecord:
    record: "AssetRecord"
    blob_sha: str


class GitHubContentsAssetRecordStore:
    """Persist one authoritative AssetRecord JSON document via Contents API."""

    def __init__(
        self, *, owner: str, repository: str, path: str, branch: str,
        transport: ContentsTransport,
    ) -> None:
        # Reuse the registration store's strict path and transport validation.
        validator = GitHubContentsRegistrationStore(
            owner=owner, repository=repository, path=path,
            branch=branch, transport=transport,
        )
        self.owner = owner
        self.repository = repository
        self.path = path
        self.branch = branch
        self.transport = transport
        self._url = validator._url

    def load(self) -> StoredAssetRecord | None:
        from .registry import AssetRecord

        try:
            response = self.transport.request(
                "GET", f"{self._url}?ref={quote(self.branch, safe='')}"
            )
        except ContentsHTTPError as exc:
            if exc.status_code == 404:
                return None
            GitHubContentsRegistrationStore._raise_mapped(exc)
        except Exception as exc:
            raise RegistrationRemoteError("asset record read failed") from exc
        try:
            encoded, encoding, sha = response["content"], response["encoding"], response["sha"]
            if encoding != "base64" or not isinstance(encoded, str):
                raise ValueError("expected base64 file content")
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing blob SHA")
            raw = base64.b64decode("".join(encoded.split()), validate=True)
            record = AssetRecord.from_json(raw.decode("utf-8"))
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise RegistrationContentError("remote asset record is invalid") from exc
        return StoredAssetRecord(record=record, blob_sha=sha)

    def create(self, record: "AssetRecord", *, message: str) -> str:
        return self._write(record, message=message, expected_sha=None)

    def update(self, record: "AssetRecord", *, expected_sha: str, message: str) -> str:
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            raise ValueError("expected_sha is required for updates")
        return self._write(record, message=message, expected_sha=expected_sha)

    def _write(self, record: "AssetRecord", *, message: str, expected_sha: str | None) -> str:
        from .registry import AssetRecord

        if not isinstance(record, AssetRecord):
            raise ValueError("record must be an AssetRecord")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty commit message")
        payload: dict[str, object] = {
            "message": message,
            "content": base64.b64encode(record.to_json().encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if expected_sha is not None:
            payload["sha"] = expected_sha
        try:
            response = self.transport.request("PUT", self._url, json=payload)
        except ContentsHTTPError as exc:
            if expected_sha is None and exc.status_code in {409, 422}:
                raise RegistrationAlreadyExistsError("asset record already exists") from exc
            GitHubContentsRegistrationStore._raise_mapped(exc)
        except Exception as exc:
            raise RegistrationRemoteError("asset record write failed") from exc
        try:
            sha = response["content"]["sha"]
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing returned blob SHA")
            return sha
        except (KeyError, TypeError, ValueError) as exc:
            raise RegistrationContentError("GitHub response omitted the asset record blob SHA") from exc
