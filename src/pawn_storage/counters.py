"""Validated counter scopes and immutable Asset ID reservations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import json
import re

from .asset_id import AssetId


_STORY_CODE = re.compile(r"^(?:sh|[a-z]{2}(?:\.[a-z]{2})*)$")
_PROJECT_CODE = re.compile(r"^[a-z0-9]+$")
_CODE_2 = re.compile(r"^[a-z]{2}$")
_CODE_3 = re.compile(r"^[a-z]{3}$")
_SCHEMA_VERSION = 1


def _aware(name: str, value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


@dataclass(frozen=True, slots=True)
class AssetIdCounterScope:
    """The complete identity of one date-partitioned Asset ID serial counter."""

    project_id: str
    project_code: str
    story_code: str
    purpose_code: str
    file_type_code: str
    upload_date_local: date

    def __post_init__(self) -> None:
        if not isinstance(self.project_id, str) or not self.project_id.strip():
            raise ValueError("project_id must be a non-empty stable identifier")
        if not isinstance(self.project_code, str) or _PROJECT_CODE.fullmatch(self.project_code) is None:
            raise ValueError("project_code must be lowercase alphanumeric")
        if not isinstance(self.story_code, str) or _STORY_CODE.fullmatch(self.story_code) is None:
            raise ValueError("story_code must be 'sh' or dot-separated two-letter lowercase segments")
        if not isinstance(self.purpose_code, str) or _CODE_2.fullmatch(self.purpose_code) is None:
            raise ValueError("purpose_code must contain two lowercase letters")
        if not isinstance(self.file_type_code, str) or _CODE_3.fullmatch(self.file_type_code) is None:
            raise ValueError("file_type_code must contain three lowercase letters")
        if not isinstance(self.upload_date_local, date) or isinstance(self.upload_date_local, datetime):
            raise ValueError("upload_date_local must be a date")
        # Reuse the canonical Asset ID parser for the DDMM validity contract.
        AssetId(
            self.project_code, self.story_code, self.purpose_code, self.file_type_code,
            self.upload_date_local.day, self.upload_date_local.month, 1,
        )


@dataclass(frozen=True, slots=True)
class AssetIdReservation:
    """A durable, non-reusable serial reservation for one operation."""

    scope: AssetIdCounterScope
    operation_id: str
    serial: int
    reserved_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.scope, AssetIdCounterScope):
            raise ValueError("scope must be an AssetIdCounterScope")
        if not isinstance(self.operation_id, str) or not self.operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        if "/" in self.operation_id or "\\" in self.operation_id:
            raise ValueError("operation_id must not contain path separators")
        if isinstance(self.serial, bool) or not isinstance(self.serial, int) or self.serial < 1:
            raise ValueError("serial must be a positive integer")
        _aware("reserved_at", self.reserved_at)

    @property
    def asset_id(self) -> str:
        """Return the canonical Asset ID represented by this reservation."""
        scope = self.scope
        return str(AssetId(
            scope.project_code, scope.story_code, scope.purpose_code,
            scope.file_type_code, scope.upload_date_local.day,
            scope.upload_date_local.month, self.serial,
        ))

    def to_dict(self) -> dict[str, object]:
        return {
            "operation_id": self.operation_id,
            "serial": self.serial,
            "reserved_at": self.reserved_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class AssetIdCounterState:
    """Immutable state for one counter scope, including its idempotency ledger."""

    scope: AssetIdCounterScope
    next_serial: int = 1
    reservations: tuple[AssetIdReservation, ...] = ()
    schema_version: int = _SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.scope, AssetIdCounterScope):
            raise ValueError("scope must be an AssetIdCounterScope")
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != _SCHEMA_VERSION
        ):
            raise ValueError(f"unsupported counter schema_version: {self.schema_version}")
        if isinstance(self.next_serial, bool) or not isinstance(self.next_serial, int) or self.next_serial < 1:
            raise ValueError("next_serial must be a positive integer")
        if not isinstance(self.reservations, tuple) or any(
            not isinstance(item, AssetIdReservation) for item in self.reservations
        ):
            raise ValueError("reservations must be a tuple of AssetIdReservation values")
        operations = [item.operation_id for item in self.reservations]
        serials = [item.serial for item in self.reservations]
        if len(set(operations)) != len(operations):
            raise ValueError("operation IDs must be unique within a counter scope")
        if len(set(serials)) != len(serials):
            raise ValueError("reserved serials must be unique within a counter scope")
        if any(item.scope != self.scope for item in self.reservations):
            raise ValueError("every reservation must match the counter scope")
        if any(item.serial >= self.next_serial for item in self.reservations):
            raise ValueError("next_serial must be greater than every reserved serial")

    def reserve(
        self, operation_id: str, *, reserved_at: datetime
    ) -> tuple["AssetIdCounterState", AssetIdReservation]:
        """Return updated state and reservation; repeated operation IDs are idempotent."""
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        _aware("reserved_at", reserved_at)
        for existing in self.reservations:
            if existing.operation_id == operation_id:
                return self, existing
        reservation = AssetIdReservation(
            scope=self.scope, operation_id=operation_id,
            serial=self.next_serial, reserved_at=reserved_at,
        )
        return (
            AssetIdCounterState(
                scope=self.scope, next_serial=self.next_serial + 1,
                reservations=self.reservations + (reservation,),
                schema_version=self.schema_version,
            ),
            reservation,
        )

    def to_dict(self) -> dict[str, object]:
        scope = self.scope
        return {
            "schema_version": self.schema_version,
            "scope": {
                "project_id": scope.project_id,
                "project_code": scope.project_code,
                "story_code": scope.story_code,
                "purpose_code": scope.purpose_code,
                "file_type_code": scope.file_type_code,
                "upload_date_local": scope.upload_date_local.isoformat(),
            },
            "next_serial": self.next_serial,
            "reservations": [
                {
                    **item.to_dict(),
                    "scope": {
                        "project_id": item.scope.project_id,
                        "project_code": item.scope.project_code,
                        "story_code": item.scope.story_code,
                        "purpose_code": item.scope.purpose_code,
                        "file_type_code": item.scope.file_type_code,
                        "upload_date_local": item.scope.upload_date_local.isoformat(),
                    },
                }
                for item in self.reservations
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "AssetIdCounterState":
        if not isinstance(value, dict):
            raise ValueError("counter state must be a JSON object")
        expected = {"schema_version", "scope", "next_serial", "reservations"}
        if set(value) != expected:
            raise ValueError("counter state fields mismatch")
        try:
            def parse_scope(data: object) -> AssetIdCounterScope:
                if not isinstance(data, dict) or set(data) != {
                    "project_id", "project_code", "story_code", "purpose_code",
                    "file_type_code", "upload_date_local",
                }:
                    raise ValueError("counter scope fields mismatch")
                return AssetIdCounterScope(
                    project_id=data["project_id"],
                    project_code=data["project_code"],
                    story_code=data["story_code"],
                    purpose_code=data["purpose_code"],
                    file_type_code=data["file_type_code"],
                    upload_date_local=date.fromisoformat(data["upload_date_local"]),
                )

            scope = parse_scope(value["scope"])
            if not isinstance(value["reservations"], list):
                raise ValueError("reservations must be a list")
            reservations = []
            for item in value["reservations"]:
                if not isinstance(item, dict) or set(item) != {
                    "scope", "operation_id", "serial", "reserved_at"
                }:
                    raise ValueError("reservation fields mismatch")
                item_scope = parse_scope(item["scope"])
                reservations.append(AssetIdReservation(
                    scope=item_scope, operation_id=item["operation_id"],
                    serial=item["serial"], reserved_at=datetime.fromisoformat(item["reserved_at"]),
                ))
            return cls(
                scope=scope, next_serial=value["next_serial"],
                reservations=tuple(reservations), schema_version=value["schema_version"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid counter state: {exc}") from exc

    @classmethod
    def from_json(cls, value: str) -> "AssetIdCounterState":
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("counter state must contain valid JSON") from exc
        return cls.from_dict(decoded)
