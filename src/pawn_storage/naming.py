"""Deterministic project-local stored filename generation."""

from __future__ import annotations

from pathlib import PurePath

from .asset_id import AssetId


def unique_stored_filename(requested_filename: str, asset_id: str) -> str:
    """Append the canonical Asset ID to a filename to make it project-unique.

    The caller-provided filename remains recognizable and its final extension
    is preserved. Asset IDs are unique within a registered project, so the
    resulting stored filename is unique even when prompts or source names repeat.
    """
    if (
        not isinstance(requested_filename, str)
        or not requested_filename.strip()
        or "/" in requested_filename
        or "\\" in requested_filename
        or "\x00" in requested_filename
    ):
        raise ValueError("requested_filename must be a non-empty filename without path separators")
    parsed = AssetId.parse(asset_id)
    name = requested_filename.strip()
    suffix = PurePath(name).suffix
    stem = name[:-len(suffix)] if suffix else name
    return f"{stem}__{parsed}{suffix}"
