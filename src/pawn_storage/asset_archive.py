"""Create and read-back verify ZIP exports before any source deletion.

This module never deletes source objects. Callers may begin a separately
authorized permanent-delete operation only after receiving verified evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
import re
from typing import Callable, Iterable, Protocol
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from .registry import AssetRecord, AssetStatus

_SAFE_OPERATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")


class AssetArchiveError(RuntimeError):
    """Base class for export creation or verification failures."""


class AssetArchiveIntegrityError(AssetArchiveError):
    """The archive or one of its members failed integrity verification."""


class AssetArchiveBackend(Protocol):
    def read(self, path: str) -> bytes: ...
    def create(self, path: str, content: bytes, *, message: str): ...


@dataclass(frozen=True, slots=True)
class VerifiedAssetArchive:
    archive_path: str
    provider_id: str
    operation_id: str
    size_bytes: int
    sha256: str
    asset_ids: tuple[str, ...]
    member_names: tuple[str, ...]
    verification_method: str


class VerifiedAssetArchiveExporter:
    """Export selected originals, previews and registry metadata to a verified ZIP.

    The ZIP is persisted with a create-only backend operation, read back from the
    provider, and verified independently. Source objects are never modified here.
    """

    def __init__(self, backend: AssetArchiveBackend) -> None:
        if backend is None or not callable(getattr(backend, "read", None)) or not callable(
            getattr(backend, "create", None)
        ):
            raise ValueError("backend must provide read() and create()")
        provider_id = getattr(backend, "provider_id", None)
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise ValueError("backend must expose a stable provider_id")
        self.backend = backend
        self.provider_id = provider_id

    @staticmethod
    def _validate_archive_path(path: str) -> None:
        if (
            not isinstance(path, str) or not path or path.startswith("/")
            or "\\" in path or "\x00" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or path.split("/")[0].lower() == ".git"
        ):
            raise ValueError("archive_path must be a safe repository-relative POSIX path")

    @staticmethod
    def _read_verified(record: AssetRecord, path: str, size: int, digest: str, role: str, backend):
        try:
            content = backend.read(path)
        except Exception as exc:
            raise AssetArchiveError(f"could not read {role} for asset {record.asset_id}") from exc
        if not isinstance(content, bytes):
            raise AssetArchiveIntegrityError(f"{role} for asset {record.asset_id} was not bytes")
        if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
            raise AssetArchiveIntegrityError(
                f"{role} for asset {record.asset_id} does not match registered size/SHA-256"
            )
        return content

    def export(
        self, records: Iterable[AssetRecord], *, archive_path: str, operation_id: str,
        before_create: Callable[[int, str], None] | None = None,
    ) -> VerifiedAssetArchive:
        self._validate_archive_path(archive_path)
        if not isinstance(operation_id, str) or not _SAFE_OPERATION_ID.fullmatch(operation_id):
            raise ValueError("operation_id must be an 8-128 character safe identifier")
        selected = tuple(records)
        if not selected or any(not isinstance(record, AssetRecord) for record in selected):
            raise ValueError("records must contain at least one AssetRecord")
        ids = tuple(record.asset_id for record in selected)
        if len(set(ids)) != len(ids):
            raise ValueError("selected Asset IDs must be unique")
        if any(record.status not in {AssetStatus.ACTIVE, AssetStatus.TRASH} for record in selected):
            raise ValueError("only active or historical Trash records can be exported")

        members: dict[str, bytes] = {}
        manifest_entries = []
        for record in selected:
            prefix = f"assets/{record.asset_id}"
            original_name = f"{prefix}/original/{record.stored_filename}"
            original = self._read_verified(
                record, record.repository_path, record.size_bytes, record.sha256,
                "original", self.backend,
            )
            members[original_name] = original
            manifest_entries.append({
                "asset_id": record.asset_id, "role": "original", "path": original_name,
                "size_bytes": len(original), "sha256": hashlib.sha256(original).hexdigest(),
                "source_path": record.repository_path,
            })
            if record.preview_path is not None:
                if record.preview_size_bytes is None or record.preview_sha256 is None:
                    raise AssetArchiveIntegrityError(
                        f"preview metadata is incomplete for asset {record.asset_id}"
                    )
                preview_name = f"{prefix}/preview/{record.asset_id}.preview"
                preview = self._read_verified(
                    record, record.preview_path, record.preview_size_bytes,
                    record.preview_sha256, "preview", self.backend,
                )
                members[preview_name] = preview
                manifest_entries.append({
                    "asset_id": record.asset_id, "role": "preview", "path": preview_name,
                    "size_bytes": len(preview), "sha256": hashlib.sha256(preview).hexdigest(),
                    "source_path": record.preview_path,
                })
            metadata_name = f"metadata/{record.asset_id}.json"
            members[metadata_name] = record.to_json().encode("utf-8")
            manifest_entries.append({
                "asset_id": record.asset_id, "role": "registry_metadata",
                "path": metadata_name, "size_bytes": len(members[metadata_name]),
                "sha256": hashlib.sha256(members[metadata_name]).hexdigest(),
            })

        manifest = json.dumps(
            {"schema_version": 1, "operation_id": operation_id,
             "asset_ids": list(ids), "members": manifest_entries},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        members["manifest.json"] = manifest
        buffer = io.BytesIO()
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
            for name in sorted(members):
                archive.writestr(name, members[name])
        archive_bytes = buffer.getvalue()
        archive_digest = hashlib.sha256(archive_bytes).hexdigest()

        # Inspect an existing path before reserving. A matching archive is
        # still passed through the callback so durable quota state is checked.
        try:
            existing_archive = self.backend.read(archive_path)
        except FileNotFoundError:
            existing_archive = None
        except Exception as exc:
            raise AssetArchiveError("could not inspect the requested archive path") from exc

        if existing_archive is not None:
            self._verify_archive(existing_archive, members, ids)
            if hashlib.sha256(existing_archive).hexdigest() != archive_digest:
                raise AssetArchiveIntegrityError(
                    "existing archive at the requested path does not match this export"
                )
            return VerifiedAssetArchive(
                archive_path=archive_path, provider_id=self.provider_id,
                operation_id=operation_id, size_bytes=len(existing_archive),
                sha256=archive_digest, asset_ids=ids,
                member_names=tuple(sorted(members)),
                verification_method="provider_readback_zip_crc_inventory_and_member_sha256",
            )

        if before_create is not None:
            if not callable(before_create):
                raise ValueError("before_create must be callable")
            before_create(len(archive_bytes), archive_digest)

        try:
            created = self.backend.create(
                archive_path, archive_bytes,
                message=f"verified asset export {operation_id}",
            )
        except Exception as create_error:
            # A create-only provider may report "already exists", or lose the
            # acknowledgement after committing. Accept neither outcome blindly:
            # exact read-back equality is the only recovery proof.
            try:
                read_back = self.backend.read(archive_path)
            except Exception as read_error:
                raise AssetArchiveError(
                    "archive create outcome is uncertain; source assets must remain untouched"
                ) from create_error
            self._verify_archive(read_back, members, ids)
            if hashlib.sha256(read_back).hexdigest() != archive_digest:
                raise AssetArchiveIntegrityError(
                    "existing archive at the requested path does not match this export"
                ) from create_error
            return VerifiedAssetArchive(
                archive_path=archive_path, provider_id=self.provider_id,
                operation_id=operation_id, size_bytes=len(read_back), sha256=archive_digest,
                asset_ids=ids, member_names=tuple(sorted(members)),
                verification_method="provider_readback_zip_crc_inventory_and_member_sha256",
            )
        if (
            getattr(created, "size_bytes", None) != len(archive_bytes)
            or getattr(created, "sha256", None) != archive_digest
        ):
            raise AssetArchiveIntegrityError(
                "provider create response did not confirm exact archive size/SHA-256"
            )
        try:
            read_back = self.backend.read(archive_path)
        except Exception as exc:
            raise AssetArchiveError(
                "archive read-back failed; source assets must remain untouched"
            ) from exc
        self._verify_archive(read_back, members, ids)
        if hashlib.sha256(read_back).hexdigest() != archive_digest:
            raise AssetArchiveIntegrityError("provider read-back archive SHA-256 mismatch")
        return VerifiedAssetArchive(
            archive_path=archive_path, provider_id=self.provider_id,
            operation_id=operation_id, size_bytes=len(read_back), sha256=archive_digest,
            asset_ids=ids, member_names=tuple(sorted(members)),
            verification_method="provider_readback_zip_crc_inventory_and_member_sha256",
        )

    @staticmethod
    def _verify_archive(raw: bytes, expected: dict[str, bytes], asset_ids: tuple[str, ...]) -> None:
        if not isinstance(raw, bytes):
            raise AssetArchiveIntegrityError("provider archive read-back was not bytes")
        try:
            with ZipFile(io.BytesIO(raw), "r") as archive:
                if archive.testzip() is not None:
                    raise AssetArchiveIntegrityError("ZIP CRC verification failed")
                names = archive.namelist()
                if len(names) != len(set(names)) or set(names) != set(expected):
                    raise AssetArchiveIntegrityError("ZIP member inventory does not match selected assets")
                for name, expected_bytes in expected.items():
                    actual = archive.read(name)
                    if (
                        len(actual) != len(expected_bytes)
                        or hashlib.sha256(actual).hexdigest() != hashlib.sha256(expected_bytes).hexdigest()
                    ):
                        raise AssetArchiveIntegrityError(f"ZIP member integrity mismatch: {name}")
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                if manifest.get("asset_ids") != list(asset_ids):
                    raise AssetArchiveIntegrityError("ZIP manifest Asset ID inventory mismatch")
        except (BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AssetArchiveIntegrityError("provider read-back is not a valid verified ZIP archive") from exc
