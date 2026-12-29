"""Parsing and validation for the approved Asset ID contract."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re


_ASSET_ID_PATTERN = re.compile(
    r"^(?P<project>[^-]+)-(?P<story>[^-]+)-(?P<purpose>[^-]+)-"
    r"(?P<file_type>[^-]+)-(?P<day>\d{2})(?P<month>\d{2})\."
    r"(?P<serial>\d{4,})$"
)


def _is_lowercase_letters(value: str, length: int) -> bool:
    return len(value) == length and value.isalpha() and value == value.lower()


@dataclass(frozen=True, slots=True)
class AssetId:
    """A validated Asset ID; year is intentionally not inferred from DDMM."""

    project_code: str
    story_code: str
    purpose_code: str
    file_type_code: str
    day: int
    month: int
    serial: int

    @classmethod
    def parse(cls, value: str) -> "AssetId":
        """Parse a canonical Asset ID or raise ValueError."""
        if not isinstance(value, str):
            raise ValueError("Asset ID must be a string")
        match = _ASSET_ID_PATTERN.fullmatch(value)
        if match is None:
            raise ValueError("Asset ID does not match the approved format")

        parts = match.groupdict()
        project = parts["project"]
        story = parts["story"]
        purpose = parts["purpose"]
        file_type = parts["file_type"]

        if not project.isalnum() or project != project.lower():
            raise ValueError("project code must be lowercase alphanumeric")
        if story != "sh" and not all(
            _is_lowercase_letters(word, 2) for word in story.split(".")
        ):
            raise ValueError("story code must be 'sh' or dot-separated two-letter words")
        if not _is_lowercase_letters(purpose, 2):
            raise ValueError("purpose code must contain two lowercase letters")
        if not _is_lowercase_letters(file_type, 3):
            raise ValueError("file type code must contain three lowercase letters")

        day, month, serial = int(parts["day"]), int(parts["month"]), int(parts["serial"])
        try:
            date(2000, month, day)  # permits 29 February without inventing a year
        except ValueError as exc:
            raise ValueError("Asset ID contains an invalid DDMM date") from exc
        if serial < 1:
            raise ValueError("Asset ID serial must be greater than zero")

        return cls(project, story, purpose, file_type, day, month, serial)

    def __str__(self) -> str:
        return (
            f"{self.project_code}-{self.story_code}-{self.purpose_code}-"
            f"{self.file_type_code}-{self.day:02d}{self.month:02d}."
            f"{self.serial:04d}"
        )
