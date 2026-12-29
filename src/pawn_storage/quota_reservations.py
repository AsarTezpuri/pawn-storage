"""Validated durable in-flight quota reservation ledger."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import json


_SCHEMA_VERSION = 1


def _aware(name: str, value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


class QuotaReservationStatus(str, Enum):
    RESERVED = "reserved"
    RECONCILIATION_REQUIRED = "reconciliation_required"
    COMMITTED = "committed"
    RELEASED = "released"


@dataclass(frozen=True, slots=True)
class QuotaReservation:
    operation_id: str
    size_bytes: int
    created_at: datetime
    status: QuotaReservationStatus = QuotaReservationStatus.RESERVED
    resolved_at: datetime | None = None
    resolution_evidence: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, str) or not self.operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        if "/" in self.operation_id or "\\" in self.operation_id:
            raise ValueError("operation_id must not contain path separators")
        if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int) or self.size_bytes < 0:
            raise ValueError("size_bytes must be a non-negative integer")
        _aware("created_at", self.created_at)
        if not isinstance(self.status, QuotaReservationStatus):
            raise ValueError("status must be a QuotaReservationStatus")
        if self.status in {QuotaReservationStatus.COMMITTED, QuotaReservationStatus.RELEASED}:
            if self.resolved_at is None or not isinstance(self.resolution_evidence, str) or not self.resolution_evidence.strip():
                raise ValueError("resolved reservations require resolved_at and evidence")
        elif self.resolved_at is not None or self.resolution_evidence is not None:
            raise ValueError("unresolved reservations cannot contain resolution metadata")
        if self.resolved_at is not None:
            _aware("resolved_at", self.resolved_at)
            if self.resolved_at < self.created_at:
                raise ValueError("resolved_at cannot be earlier than created_at")

    def to_dict(self) -> dict[str, object]:
        return {
            "operation_id": self.operation_id,
            "size_bytes": self.size_bytes,
            "created_at": self.created_at.isoformat(),
            "status": self.status.value,
            "resolved_at": self.resolved_at.isoformat() if self.resolved_at else None,
            "resolution_evidence": self.resolution_evidence,
        }


@dataclass(frozen=True, slots=True)
class QuotaReservationLedger:
    """Append-only project reservation history with derived outstanding bytes."""

    project_id: str
    reservations: tuple[QuotaReservation, ...] = ()
    schema_version: int = _SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.project_id, str) or not self.project_id.strip():
            raise ValueError("project_id must be a non-empty string")
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != _SCHEMA_VERSION
        ):
            raise ValueError(f"unsupported quota reservation schema_version: {self.schema_version}")
        if not isinstance(self.reservations, tuple) or any(
            not isinstance(item, QuotaReservation) for item in self.reservations
        ):
            raise ValueError("reservations must be a tuple of QuotaReservation values")
        operation_ids = [item.operation_id for item in self.reservations]
        if len(set(operation_ids)) != len(operation_ids):
            raise ValueError("operation IDs must be unique within a project ledger")

    @property
    def reserved_bytes(self) -> int:
        """Bytes still held by reserved or uncertain operations."""
        return sum(
            item.size_bytes for item in self.reservations
            if item.status in {
                QuotaReservationStatus.RESERVED,
                QuotaReservationStatus.RECONCILIATION_REQUIRED,
            }
        )

    def reserve(
        self, operation_id: str, size_bytes: int, *, created_at: datetime
    ) -> tuple["QuotaReservationLedger", QuotaReservation]:
        _aware("created_at", created_at)
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
            raise ValueError("size_bytes must be a non-negative integer")
        for existing in self.reservations:
            if existing.operation_id == operation_id:
                if existing.size_bytes != size_bytes:
                    raise ValueError("operation ID already exists with a different reservation size")
                return self, existing
        reservation = QuotaReservation(
            operation_id=operation_id, size_bytes=size_bytes, created_at=created_at
        )
        return (
            QuotaReservationLedger(
                project_id=self.project_id,
                reservations=self.reservations + (reservation,),
                schema_version=self.schema_version,
            ),
            reservation,
        )

    def mark_reconciliation_required(
        self, operation_id: str
    ) -> "QuotaReservationLedger":
        found = False
        updated = []
        for item in self.reservations:
            if item.operation_id != operation_id:
                updated.append(item)
                continue
            found = True
            if item.status == QuotaReservationStatus.RECONCILIATION_REQUIRED:
                return self
            if item.status != QuotaReservationStatus.RESERVED:
                raise ValueError("only an unresolved reservation can require reconciliation")
            updated.append(QuotaReservation(
                operation_id=item.operation_id, size_bytes=item.size_bytes,
                created_at=item.created_at,
                status=QuotaReservationStatus.RECONCILIATION_REQUIRED,
            ))
        if not found:
            raise ValueError("quota reservation operation ID was not found")
        return QuotaReservationLedger(self.project_id, tuple(updated), self.schema_version)

    def resolve(
        self,
        operation_id: str,
        *,
        outcome: QuotaReservationStatus,
        resolved_at: datetime,
        evidence: str,
    ) -> "QuotaReservationLedger":
        if outcome not in {QuotaReservationStatus.COMMITTED, QuotaReservationStatus.RELEASED}:
            raise ValueError("outcome must be committed or released")
        _aware("resolved_at", resolved_at)
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("resolution evidence must be a non-empty string")
        found = False
        updated = []
        for item in self.reservations:
            if item.operation_id != operation_id:
                updated.append(item)
                continue
            found = True
            if item.status == outcome:
                return self
            if item.status not in {
                QuotaReservationStatus.RESERVED,
                QuotaReservationStatus.RECONCILIATION_REQUIRED,
            }:
                raise ValueError("quota reservation has already been resolved differently")
            updated.append(QuotaReservation(
                operation_id=item.operation_id,
                size_bytes=item.size_bytes,
                created_at=item.created_at,
                status=outcome,
                resolved_at=resolved_at,
                resolution_evidence=evidence,
            ))
        if not found:
            raise ValueError("quota reservation operation ID was not found")
        return QuotaReservationLedger(self.project_id, tuple(updated), self.schema_version)

    def committed_bytes_after(self, snapshot_verified_at: datetime) -> int:
        """Committed bytes not yet represented by the supplied inventory snapshot.

        A snapshot timestamp equal to a commit timestamp is treated
        conservatively as stale with respect to that commit.
        """
        _aware("snapshot_verified_at", snapshot_verified_at)
        return sum(
            item.size_bytes for item in self.reservations
            if item.status == QuotaReservationStatus.COMMITTED
            and item.resolved_at is not None
            and item.resolved_at >= snapshot_verified_at
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "reservations": [item.to_dict() for item in self.reservations],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "QuotaReservationLedger":
        if not isinstance(value, dict) or set(value) != {
            "schema_version", "project_id", "reservations"
        }:
            raise ValueError("quota reservation ledger fields mismatch")
        if not isinstance(value["reservations"], list):
            raise ValueError("reservations must be a list")
        try:
            reservations = []
            for item in value["reservations"]:
                if not isinstance(item, dict) or set(item) != {
                    "operation_id", "size_bytes", "created_at", "status",
                    "resolved_at", "resolution_evidence",
                }:
                    raise ValueError("quota reservation fields mismatch")
                reservations.append(QuotaReservation(
                    operation_id=item["operation_id"],
                    size_bytes=item["size_bytes"],
                    created_at=datetime.fromisoformat(item["created_at"]),
                    status=QuotaReservationStatus(item["status"]),
                    resolved_at=(
                        datetime.fromisoformat(item["resolved_at"])
                        if item["resolved_at"] is not None else None
                    ),
                    resolution_evidence=item["resolution_evidence"],
                ))
            return cls(
                project_id=value["project_id"],
                reservations=tuple(reservations),
                schema_version=value["schema_version"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid quota reservation ledger: {exc}") from exc

    @classmethod
    def from_json(cls, value: str) -> "QuotaReservationLedger":
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("quota reservation ledger must contain valid JSON") from exc
        return cls.from_dict(decoded)
