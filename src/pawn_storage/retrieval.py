"""Registry-bound, hash-verified retrieval of original and preview asset bytes."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Callable, Protocol

from .asset_id import AssetId
from .binary_store import BinaryObjectNotFoundError
from .registry import AssetRecord, AssetStatus


class AssetRetrievalError(RuntimeError):
    """Base class for verified asset retrieval failures."""


class AssetRecordNotFoundError(AssetRetrievalError):
    """No authoritative registry record exists for the requested Asset ID."""


class AssetUnavailableError(AssetRetrievalError):
    """The asset is not in a state that permits retrieval."""


class AssetBinaryMissingError(AssetRetrievalError):
    """The registry points to a binary object that is not present."""


class AssetIntegrityError(AssetRetrievalError):
    """Retrieved bytes do not match the authoritative registry metadata."""


class StoredAssetRecordReader(Protocol):
    def load(self) -> object | None: ...


class BinaryObjectReader(Protocol):
    def read(self, path: str) -> bytes: ...


@dataclass(frozen=True, slots=True)
class AssetRetrievalReceipt:
    """Verified asset content and the exact registry record used to authorize it."""

    record: AssetRecord
    content: bytes
    preview_content: bytes | None


class VerifiedAssetRetrievalService:
    """Read asset bytes only through a validated project record and SHA-256 check.

    The resolver is supplied by the trusted host and must map a parsed Asset ID
    to the corresponding authoritative record document. Caller input is never
    used directly as an arbitrary repository path.
    """

    def __init__(
        self,
        *,
        project_id: str,
        project_code: str,
        required_paths: tuple[str, ...],
        record_store_resolver: Callable[[str], StoredAssetRecordReader],
        binary_store: BinaryObjectReader,
    ) -> None:
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id must be a non-empty string")
        if (
            not isinstance(project_code, str)
            or not project_code
            or not project_code.isascii()
            or not project_code.isalnum()
            or project_code != project_code.lower()
        ):
            raise ValueError("project_code must be lowercase alphanumeric")
        if not isinstance(required_paths, tuple) or not required_paths:
            raise ValueError("required_paths must be a non-empty tuple")
        for root in required_paths:
            if (
                not isinstance(root, str)
                or not root
                or root.startswith("/")
                or "\\" in root
                or "\x00" in root
                or any(part in {"", ".", ".."} for part in root.split("/"))
                or ":" in root.split("/")[0]
            ):
                raise ValueError("required_paths must contain safe repository-relative paths")
        if len(set(required_paths)) != len(required_paths):
            raise ValueError("required_paths must not contain duplicates")
        if not callable(record_store_resolver):
            raise ValueError("record_store_resolver must be callable")
        if binary_store is None or not callable(getattr(binary_store, "read", None)):
            raise ValueError("binary_store must provide read(path)")
        self.project_id = project_id
        self.project_code = project_code
        self.required_paths = required_paths
        self.record_store_resolver = record_store_resolver
        self.binary_store = binary_store

    def retrieve(
        self,
        asset_id: str,
        *,
        include_preview: bool = False,
        allow_trash: bool = False,
    ) -> AssetRetrievalReceipt:
        if not isinstance(include_preview, bool) or not isinstance(allow_trash, bool):
            raise ValueError("include_preview and allow_trash must be booleans")
        parsed = AssetId.parse(asset_id)
        if parsed.project_code != self.project_code:
            raise AssetRetrievalError("Asset ID belongs to another project code")
        stored = self.record_store_resolver(str(parsed)).load()
        if stored is None:
            raise AssetRecordNotFoundError("asset registry record does not exist")
        record = getattr(stored, "record", None)
        if not isinstance(record, AssetRecord):
            raise AssetRetrievalError("record store returned an invalid stored asset record")
        if record.project_id != self.project_id:
            raise AssetRetrievalError("asset record belongs to another project")
        if record.asset_id != str(parsed):
            raise AssetRecordNotFoundError("requested Asset ID does not match the loaded record")
        self._validate_registered_path(record.repository_path, "original")
        if record.preview_path is not None:
            self._validate_registered_path(record.preview_path, "preview")
        if record.status is AssetStatus.PERMANENTLY_DELETED:
            raise AssetUnavailableError("permanently deleted assets cannot be retrieved")
        if record.status is AssetStatus.TRASH and not allow_trash:
            raise AssetUnavailableError("asset is in Trash; explicit allow_trash is required")

        content = self._read_verified(
            asset_id=record.asset_id, role="original",
            path=record.repository_path, expected_size=record.size_bytes,
            expected_sha256=record.sha256,
        )
        preview_content = None
        if include_preview and record.preview_path is not None:
            preview_content = self._read_verified(
                asset_id=record.asset_id, role="preview",
                path=record.preview_path, expected_size=record.preview_size_bytes,
                expected_sha256=record.preview_sha256,
            )
        return AssetRetrievalReceipt(record, content, preview_content)

    def _validate_registered_path(self, path: str, role: str) -> None:
        if not isinstance(path, str) or not any(
            path == root or path.startswith(root + "/")
            for root in self.required_paths
        ):
            raise AssetRetrievalError(
                f"registry {role} path is outside this project's registered paths"
            )

    def _read_verified(
        self,
        *,
        asset_id: str,
        role: str,
        path: str,
        expected_size: int,
        expected_sha256: str,
    ) -> bytes:
        try:
            content = self.binary_store.read(path)
        except BinaryObjectNotFoundError as exc:
            raise AssetBinaryMissingError(
                f"registry {role} object is missing for Asset ID {asset_id}"
            ) from exc
        if not isinstance(content, bytes):
            raise AssetIntegrityError(f"binary store returned non-bytes for {role}")
        actual_sha256 = hashlib.sha256(content).hexdigest()
        if len(content) != expected_size or actual_sha256 != expected_sha256:
            raise AssetIntegrityError(
                f"retrieved {role} bytes do not match registry size/SHA-256 for Asset ID {asset_id}"
            )
        return content
