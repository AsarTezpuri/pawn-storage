"""GitHub-backed binary object storage using the Contents and Git Blobs APIs.

The caller supplies an authenticated transport. This module never manages tokens,
performs production initialization, or retries ambiguous writes automatically.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from dataclasses import dataclass
from typing import Mapping, Protocol
from urllib.parse import quote

from .persistence import ContentsHTTPError

_MAX_OBJECT_BYTES = 100_000_000
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class BinaryContentsTransport(Protocol):
    def request(
        self, method: str, url: str, *, json: Mapping[str, object] | None = None
    ) -> Mapping[str, object]:
        """Perform an authenticated GitHub API request."""


class BinaryObjectStoreError(Exception):
    """Base class for binary object store failures."""


class BinaryObjectAlreadyExistsError(BinaryObjectStoreError):
    pass


class BinaryObjectNotFoundError(BinaryObjectStoreError):
    pass


class BinaryObjectConflictError(BinaryObjectStoreError):
    pass


class BinaryObjectPermissionError(BinaryObjectStoreError):
    pass


class BinaryObjectRateLimitError(BinaryObjectStoreError):
    pass


class BinaryObjectRemoteError(BinaryObjectStoreError):
    """Remote outcome may be unknown; inspect before any retry."""


class BinaryObjectIntegrityError(BinaryObjectStoreError):
    pass


@dataclass(frozen=True, slots=True)
class BinaryObjectEvidence:
    path: str
    size_bytes: int
    sha256: str
    remote_blob_sha: str


class GitHubContentsBinaryObjectStore:
    """Create-only binary objects in a GitHub repository branch.

    GitHub's Contents API is used for writes/deletes; Git Blobs API is used
    for reads so content is available even when the Contents response omits
    base64 data for files larger than 1 MB. GitHub limits this API workflow
    to objects no larger than 100 MB.
    """

    def __init__(
        self, *, owner: str, repository: str, branch: str,
        transport: BinaryContentsTransport,
    ) -> None:
        for name, value in (("owner", owner), ("repository", repository), ("branch", branch)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide request(method, url, json=...)")
        self.owner = owner
        self.repository = repository
        self.branch = branch
        self.transport = transport
        self._contents_root = (
            f"https://api.github.com/repos/{quote(owner, safe='')}/"
            f"{quote(repository, safe='')}/contents/"
        )
        self._blobs_root = (
            f"https://api.github.com/repos/{quote(owner, safe='')}/"
            f"{quote(repository, safe='')}/git/blobs/"
        )

    @staticmethod
    def _validate_path(path: str) -> None:
        if (
            not isinstance(path, str) or not path or path.startswith("/")
            or "\\" in path or "\x00" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or path.split("/")[0].lower() == ".git"
        ):
            raise ValueError("path must be a safe repository-relative POSIX path")

    def _contents_url(self, path: str) -> str:
        self._validate_path(path)
        return self._contents_root + quote(path, safe="/")

    @staticmethod
    def _raise_http(exc: ContentsHTTPError, *, creating: bool = False) -> None:
        if creating and exc.status_code in {409, 422}:
            raise BinaryObjectAlreadyExistsError("binary object already exists; create-only write refused") from exc
        if exc.status_code == 404:
            raise BinaryObjectNotFoundError("binary object does not exist") from exc
        if exc.status_code in {409, 412}:
            raise BinaryObjectConflictError("binary object changed; inspect before retrying") from exc
        if exc.status_code in {401, 403}:
            raise BinaryObjectPermissionError("repository access was denied") from exc
        if exc.status_code == 429:
            raise BinaryObjectRateLimitError("GitHub rate limit reached") from exc
        raise BinaryObjectRemoteError(f"GitHub binary request failed with HTTP {exc.status_code}") from exc

    def _request(self, method: str, url: str, *, json: Mapping[str, object] | None = None) -> Mapping[str, object]:
        try:
            return self.transport.request(method, url, json=json)
        except ContentsHTTPError:
            raise
        except Exception as exc:
            raise BinaryObjectRemoteError(
                "binary request outcome may be unknown; inspect remote state before retrying"
            ) from exc

    def _metadata(self, path: str) -> tuple[str, int]:
        url = f"{self._contents_url(path)}?ref={quote(self.branch, safe='')}"
        try:
            response = self._request("GET", url)
        except ContentsHTTPError as exc:
            self._raise_http(exc)
        try:
            sha = response["sha"]
            size = response["size"]
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing remote blob SHA")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise ValueError("invalid remote object size")
            return sha, size
        except (KeyError, TypeError, ValueError) as exc:
            raise BinaryObjectIntegrityError("GitHub omitted valid binary object metadata") from exc

    def _read_blob(self, blob_sha: str) -> bytes:
        try:
            response = self._request("GET", self._blobs_root + quote(blob_sha, safe=""))
            encoded = response["content"]
            encoding = response["encoding"]
            if encoding != "base64" or not isinstance(encoded, str):
                raise ValueError("expected base64 Git blob content")
            return base64.b64decode("".join(encoded.split()), validate=True)
        except ContentsHTTPError as exc:
            self._raise_http(exc)
        except (KeyError, TypeError, ValueError, binascii.Error) as exc:
            raise BinaryObjectIntegrityError("GitHub returned invalid binary blob content") from exc

    def inspect(self, path: str) -> BinaryObjectEvidence:
        blob_sha, reported_size = self._metadata(path)
        content = self._read_blob(blob_sha)
        if len(content) != reported_size:
            raise BinaryObjectIntegrityError("remote object size does not match blob content")
        return BinaryObjectEvidence(
            path=path, size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(), remote_blob_sha=blob_sha,
        )

    def read(self, path: str) -> bytes:
        blob_sha, reported_size = self._metadata(path)
        content = self._read_blob(blob_sha)
        if len(content) != reported_size:
            raise BinaryObjectIntegrityError("remote object size does not match blob content")
        return content

    def create(self, path: str, content: bytes, *, message: str) -> BinaryObjectEvidence:
        self._validate_path(path)
        if not isinstance(content, bytes):
            raise TypeError("content must be bytes")
        if not content:
            raise ValueError("empty binary objects are not accepted")
        if len(content) > _MAX_OBJECT_BYTES:
            raise ValueError("binary object exceeds GitHub's 100 MB Contents API limit")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty commit message")
        payload = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": self.branch,
        }
        try:
            self._request("PUT", self._contents_url(path), json=payload)
        except ContentsHTTPError as exc:
            self._raise_http(exc, creating=True)
        # A transport timeout after commit is intentionally propagated as an
        # ambiguous error. Caller must inspect(path), never blindly upload again.
        evidence = self.inspect(path)
        expected = hashlib.sha256(content).hexdigest()
        if evidence.size_bytes != len(content) or evidence.sha256 != expected:
            raise BinaryObjectIntegrityError("uploaded object failed read-back verification")
        return evidence

    def delete(
        self, path: str, *, expected_sha256: str, message: str,
    ) -> BinaryObjectEvidence:
        self._validate_path(path)
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
            raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty commit message")
        evidence = self.inspect(path)
        if evidence.sha256 != expected_sha256:
            raise BinaryObjectConflictError("object identity changed; refusing deletion")
        payload = {"message": message, "sha": evidence.remote_blob_sha, "branch": self.branch}
        try:
            self._request("DELETE", self._contents_url(path), json=payload)
        except ContentsHTTPError as exc:
            self._raise_http(exc)
        return evidence
