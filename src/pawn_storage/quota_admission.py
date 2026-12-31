"""Quota admission against a verified inventory snapshot and durable ledger."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from .quota import DEFAULT_QUOTA_POLICY, QuotaPolicy
from .quota_persistence import (
    GitHubContentsQuotaReservationStore, QuotaLedgerAlreadyExistsError,
    QuotaLedgerConflictError, QuotaLedgerRemoteError,
)
from .quota_reservations import QuotaReservation, QuotaReservationLedger, QuotaReservationStatus


class MutationGuard(Protocol):
    """A per-project single-writer queue lease/context manager."""
    def __enter__(self) -> object: ...
    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool | None: ...


@dataclass(frozen=True, slots=True)
class MeasuredUsageSnapshot:
    """Verified inventory totals; source_ref identifies the measured repository state."""
    active_asset_bytes: int
    trash_asset_bytes: int
    preview_bytes: int
    source_ref: str
    verified_at: datetime
    metadata_bytes: int = 0
    archive_bytes: int = 0
    final_video_bytes: int = 0

    def __post_init__(self) -> None:
        for name in (
            "active_asset_bytes", "trash_asset_bytes", "preview_bytes",
            "metadata_bytes", "archive_bytes", "final_video_bytes",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer number of bytes")
        if not isinstance(self.source_ref, str) or not self.source_ref.strip():
            raise ValueError("source_ref must identify the verified source commit/reference")
        if not isinstance(self.verified_at, datetime) or self.verified_at.tzinfo is None or self.verified_at.utcoffset() is None:
            raise ValueError("verified_at must be timezone-aware")

    @property
    def measured_bytes(self) -> int:
        return (
            self.active_asset_bytes + self.trash_asset_bytes + self.preview_bytes
            + self.metadata_bytes + self.archive_bytes + self.final_video_bytes
        )


class QuotaAdmissionError(Exception):
    """Base class for quota admission failures."""


class MissingUsageSnapshotError(QuotaAdmissionError):
    """No verified inventory snapshot was supplied."""


class StaleUsageSnapshotError(QuotaAdmissionError):
    """The supplied inventory snapshot is too old or from the future."""


class QuotaExceededError(QuotaAdmissionError):
    """A requested reservation would exceed the configured hard quota."""
    def __init__(self, *, projected_bytes: int, hard_limit_bytes: int) -> None:
        self.projected_bytes = projected_bytes
        self.hard_limit_bytes = hard_limit_bytes
        super().__init__(
            f"quota exceeded: projected {projected_bytes} bytes exceeds hard limit {hard_limit_bytes} bytes"
        )


class QuotaAdmissionConflictError(QuotaAdmissionError):
    """Reservation outcome could not be confirmed after bounded reconciliation."""


class QuotaOperationAlreadyResolvedError(QuotaAdmissionError):
    """An operation ID already exists as a committed or released reservation."""


@dataclass(frozen=True, slots=True)
class QuotaAdmissionResult:
    reservation: QuotaReservation
    measured_bytes: int
    outstanding_reserved_bytes: int
    effective_usage_bytes: int
    projected_usage_bytes: int
    quota_status: str
    already_reserved: bool
    ledger: QuotaReservationLedger


class QuotaAdmissionService:
    """Admit and persist reservations while holding the caller project queue lease.

    The guard must be the consuming application approved per-project single-writer
    queue context. This service does not create a distributed lock. Admission also
    carries forward committed uploads newer than the supplied inventory snapshot,
    preventing stale scans from temporarily freeing already-consumed quota.
    """
    def __init__(
        self, store: GitHubContentsQuotaReservationStore, *,
        mutation_guard: MutationGuard, policy: QuotaPolicy = DEFAULT_QUOTA_POLICY,
        max_snapshot_age: timedelta = timedelta(minutes=5),
        max_attempts: int = 3,
        commit_message: str = "Reserve project quota bytes",
    ) -> None:
        if store is None or not all(callable(getattr(store, name, None)) for name in ("load", "create", "update")):
            raise ValueError("store must provide load, create and update methods")
        if not isinstance(getattr(store, "project_id", None), str) or not store.project_id.strip():
            raise ValueError("store must expose a non-empty project_id")
        if mutation_guard is None or not callable(getattr(mutation_guard, "__enter__", None)) or not callable(getattr(mutation_guard, "__exit__", None)):
            raise ValueError("mutation_guard must be the per-project single-writer queue context manager")
        if not isinstance(policy, QuotaPolicy):
            raise ValueError("policy must be a QuotaPolicy")
        if not isinstance(max_snapshot_age, timedelta) or max_snapshot_age < timedelta(0):
            raise ValueError("max_snapshot_age must be a non-negative timedelta")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if not isinstance(commit_message, str) or not commit_message.strip():
            raise ValueError("commit_message must be a non-empty string")
        self.store = store
        self.mutation_guard = mutation_guard
        self.policy = policy
        self.max_snapshot_age = max_snapshot_age
        self.max_attempts = max_attempts
        self.commit_message = commit_message

    def admit(
        self, operation_id: str, requested_bytes: int, *,
        snapshot: MeasuredUsageSnapshot | None, now: datetime,
    ) -> QuotaAdmissionResult:
        """Reserve quota while acquiring the configured project mutation guard."""
        return self._admit(
            operation_id, requested_bytes, snapshot=snapshot, now=now,
            guard_held=False,
        )

    def admit_under_guard(
        self, operation_id: str, requested_bytes: int, *,
        snapshot: MeasuredUsageSnapshot | None, now: datetime,
    ) -> QuotaAdmissionResult:
        """Reserve quota when the caller already holds this service's project guard.

        Intended for a larger mutation workflow such as an end-to-end upload.
        The caller must hold the exact configured guard for the full operation.
        """
        return self._admit(
            operation_id, requested_bytes, snapshot=snapshot, now=now,
            guard_held=True,
        )

    def _admit(
        self, operation_id: str, requested_bytes: int, *,
        snapshot: MeasuredUsageSnapshot | None, now: datetime,
        guard_held: bool,
    ) -> QuotaAdmissionResult:
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        if isinstance(requested_bytes, bool) or not isinstance(requested_bytes, int) or requested_bytes < 0:
            raise ValueError("requested_bytes must be a non-negative integer number of bytes")
        if snapshot is None:
            raise MissingUsageSnapshotError("a verified measured-usage snapshot is required")
        if not isinstance(snapshot, MeasuredUsageSnapshot):
            raise ValueError("snapshot must be a MeasuredUsageSnapshot")
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        age = now - snapshot.verified_at
        if age < timedelta(0) or age > self.max_snapshot_age:
            raise StaleUsageSnapshotError("measured-usage snapshot is stale or dated in the future")

        with (nullcontext() if guard_held else self.mutation_guard):
            last_error: Exception | None = None
            for _ in range(self.max_attempts):
                stored = self.store.load()
                ledger = stored.ledger if stored is not None else QuotaReservationLedger(self.store.project_id)
                if ledger.project_id != self.store.project_id:
                    raise ValueError("loaded quota ledger belongs to another project")
                existing = next((item for item in ledger.reservations if item.operation_id == operation_id), None)
                if existing is not None:
                    if existing.size_bytes != requested_bytes:
                        raise ValueError("operation ID already exists with a different reservation size")
                    if existing.status not in {QuotaReservationStatus.RESERVED, QuotaReservationStatus.RECONCILIATION_REQUIRED}:
                        raise QuotaOperationAlreadyResolvedError("operation ID already has a resolved quota reservation")
                    # Include unresolved reservations and completed uploads that
                    # the caller's older inventory snapshot cannot yet contain.
                    outstanding = (
                        ledger.reserved_bytes
                        + ledger.committed_bytes_after(snapshot.verified_at)
                    )
                    effective = snapshot.measured_bytes + outstanding
                    return QuotaAdmissionResult(
                        existing, snapshot.measured_bytes, outstanding, effective,
                        effective, self.policy.status(effective), True, ledger,
                    )

                outstanding = (
                    ledger.reserved_bytes
                    + ledger.committed_bytes_after(snapshot.verified_at)
                )
                effective = snapshot.measured_bytes + outstanding
                projected = effective + requested_bytes
                if projected > self.policy.hard_limit_bytes:
                    raise QuotaExceededError(projected_bytes=projected, hard_limit_bytes=self.policy.hard_limit_bytes)
                updated, reservation = ledger.reserve(operation_id, requested_bytes, created_at=now)
                try:
                    if stored is None:
                        self.store.create(updated, message=self.commit_message)
                    else:
                        self.store.update(updated, expected_sha=stored.blob_sha, message=self.commit_message)
                    return QuotaAdmissionResult(
                        reservation, snapshot.measured_bytes, outstanding + requested_bytes,
                        effective, projected, self.policy.status(projected), False, updated,
                    )
                except (QuotaLedgerAlreadyExistsError, QuotaLedgerConflictError, QuotaLedgerRemoteError) as exc:
                    # Reload next iteration: detect a write that committed despite a lost response.
                    last_error = exc
            raise QuotaAdmissionConflictError("could not confirm quota reservation after bounded reconciliation") from last_error
