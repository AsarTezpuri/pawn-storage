"""Trusted GitHub tree inventory loader for complete project quota measurement."""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
import json
from typing import Callable, Mapping
from urllib.parse import quote

from .persistence import ContentsHTTPError
from .project import ProjectRegistration
from .quota_admission import MeasuredUsageSnapshot
from .registry import AssetRecord, AssetStatus


class RepositoryInventoryError(RuntimeError):
    """The registered repository inventory could not be verified completely."""


class GitHubRepositoryInventoryLoader:
    """Measure every stored byte under registered project roots from one Git tree.

    Roots are explicit to avoid guessing where a consuming project stores assets,
    previews, registry metadata, archives and final videos. A recursive tree marked
    truncated, malformed registry record, missing referenced object, unregistered
    path, or size mismatch fails closed.
    """

    def __init__(
        self, *, transport, registration: ProjectRegistration,
        asset_root: str, preview_root: str, registry_root: str,
        archive_root: str, final_video_root: str,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(registration, ProjectRegistration):
            raise ValueError("registration must be a ProjectRegistration")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide authenticated request(method, url)")
        roots = {
            "asset_root": asset_root, "preview_root": preview_root,
            "registry_root": registry_root, "archive_root": archive_root,
            "final_video_root": final_video_root,
        }
        for name, path in roots.items():
            if (
                not isinstance(path, str) or not path or path.startswith("/")
                or "\\" in path or "\x00" in path
                or any(part in {"", ".", ".."} for part in path.split("/"))
            ):
                raise ValueError(f"{name} must be a safe repository-relative path")
            if not any(path == root or path.startswith(root.rstrip("/") + "/") for root in registration.required_paths):
                raise ValueError(f"{name} is outside registered project roots")
        if len(set(roots.values())) != len(roots):
            raise ValueError("inventory category roots must be distinct")
        if clock is not None and not callable(clock):
            raise ValueError("clock must be callable")
        self.transport = transport
        self.registration = registration
        self.roots = roots
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._repo = (
            f"https://api.github.com/repos/{quote(registration.repository_owner, safe='')}/"
            f"{quote(registration.repository_name, safe='')}"
        )

    @staticmethod
    def _within(path: str, root: str) -> bool:
        return path == root or path.startswith(root.rstrip("/") + "/")

    def _get(self, url: str) -> Mapping[str, object]:
        try:
            result = self.transport.request("GET", url)
        except ContentsHTTPError as exc:
            raise RepositoryInventoryError(
                f"GitHub inventory request failed with HTTP {exc.status_code}"
            ) from exc
        except Exception as exc:
            raise RepositoryInventoryError("GitHub inventory request failed; usage is unknown") from exc
        if not isinstance(result, Mapping):
            raise RepositoryInventoryError("GitHub inventory response is not an object")
        return result

    def _tree(self) -> tuple[str, dict[str, tuple[int, str]]]:
        url = (
            f"{self._repo}/git/trees/{quote(self.registration.default_branch, safe='')}"
            "?recursive=1"
        )
        response = self._get(url)
        tree_sha, entries, truncated = response.get("sha"), response.get("tree"), response.get("truncated")
        if not isinstance(tree_sha, str) or not tree_sha:
            raise RepositoryInventoryError("GitHub tree omitted its immutable commit/tree reference")
        if truncated is not False or not isinstance(entries, list):
            raise RepositoryInventoryError("GitHub returned an incomplete or malformed recursive tree")
        indexed: dict[str, tuple[int, str]] = {}
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise RepositoryInventoryError("GitHub tree contains a malformed entry")
            path, kind, size, sha = entry.get("path"), entry.get("type"), entry.get("size"), entry.get("sha")
            if kind != "blob":
                continue
            if (
                not isinstance(path, str) or not path or path.startswith("/")
                or "\\" in path or "\x00" in path
                or any(part in {"", ".", ".."} for part in path.split("/"))
                or isinstance(size, bool) or not isinstance(size, int) or size < 0
                or not isinstance(sha, str) or not sha
            ):
                raise RepositoryInventoryError("GitHub tree contains an invalid blob entry")
            if path in indexed:
                raise RepositoryInventoryError("GitHub tree contains duplicate paths")
            indexed[path] = (size, sha)
        return tree_sha, indexed

    def _read_json_blob(self, sha: str) -> str:
        response = self._get(f"{self._repo}/git/blobs/{quote(sha, safe='')}")
        encoded, encoding = response.get("content"), response.get("encoding")
        if encoding != "base64" or not isinstance(encoded, str):
            raise RepositoryInventoryError("registry blob is not base64 encoded")
        try:
            return base64.b64decode("".join(encoded.split()), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise RepositoryInventoryError("registry blob is not valid UTF-8 JSON") from exc

    def __call__(self) -> MeasuredUsageSnapshot:
        """Allow trusted host factories to inject this loader as a snapshot callback."""
        return self.load()

    def load(self) -> MeasuredUsageSnapshot:
        """Return a fresh exact-size snapshot for the registered branch."""
        registration = self.registration
        tree_sha, files = self._tree()
        allowed = [
            path for path in files
            if any(self._within(path, root) for root in registration.required_paths)
        ]
        if not allowed:
            raise RepositoryInventoryError("registered project roots contain no measurable files")
        records: list[AssetRecord] = []
        for path in allowed:
            if self._within(path, self.roots["registry_root"]) and path.endswith(".json"):
                size, sha = files[path]
                try:
                    record = AssetRecord.from_json(self._read_json_blob(sha))
                except Exception as exc:
                    raise RepositoryInventoryError(f"authoritative asset registry record is invalid: {path}") from exc
                if record.project_id != registration.project_id:
                    raise RepositoryInventoryError("registry record belongs to a different project")
                records.append(record)

        by_original: dict[str, AssetRecord] = {}
        by_preview: dict[str, AssetRecord] = {}
        for record in records:
            if record.status is not AssetStatus.PERMANENTLY_DELETED:
                if record.repository_path in by_original:
                    raise RepositoryInventoryError("multiple registry records claim one source object")
                by_original[record.repository_path] = record
            if record.status is not AssetStatus.PERMANENTLY_DELETED and record.preview_path is not None:
                if record.preview_path in by_preview:
                    raise RepositoryInventoryError("multiple registry records claim one preview object")
                by_preview[record.preview_path] = record

        active = trash = previews = metadata = archives = videos = 0
        seen_sources: set[str] = set()
        seen_previews: set[str] = set()
        for path in allowed:
            size, _ = files[path]
            if self._within(path, self.roots["registry_root"]):
                metadata += size
            elif self._within(path, self.roots["preview_root"]):
                record = by_preview.get(path)
                if record is None or record.preview_size_bytes != size:
                    raise RepositoryInventoryError(f"preview has no matching registry evidence or size: {path}")
                previews += size
                seen_previews.add(path)
            elif self._within(path, self.roots["archive_root"]):
                archives += size
            elif self._within(path, self.roots["final_video_root"]):
                if not path.lower().endswith(".mp4"):
                    raise RepositoryInventoryError(f"non-MP4 object found in final-video root: {path}")
                videos += size
            elif self._within(path, self.roots["asset_root"]):
                record = by_original.get(path)
                if record is None or record.size_bytes != size:
                    raise RepositoryInventoryError(f"source asset has no matching registry evidence or size: {path}")
                if record.status is AssetStatus.ACTIVE:
                    active += size
                elif record.status is AssetStatus.TRASH:
                    trash += size
                else:
                    raise RepositoryInventoryError(f"permanently deleted source remains stored: {path}")
                seen_sources.add(path)
            else:
                metadata += size

        missing_sources = set(by_original) - seen_sources
        missing_previews = set(by_preview) - seen_previews
        if missing_sources or missing_previews:
            raise RepositoryInventoryError(
                "registry references missing stored objects; inventory cannot be trusted"
            )
        verified_at = self.clock()
        if not isinstance(verified_at, datetime) or verified_at.tzinfo is None or verified_at.utcoffset() is None:
            raise RepositoryInventoryError("inventory clock must return an aware datetime")
        return MeasuredUsageSnapshot(
            active_asset_bytes=active, trash_asset_bytes=trash,
            preview_bytes=previews, metadata_bytes=metadata,
            archive_bytes=archives, final_video_bytes=videos,
            source_ref=f"git-tree:{tree_sha}", verified_at=verified_at,
        )
