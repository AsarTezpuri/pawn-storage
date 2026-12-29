"""Idempotent orchestration for durable Asset ID reservations."""

from __future__ import annotations

from datetime import datetime

from .counter_persistence import (
    CounterAlreadyExistsError,
    CounterConflictError,
    CounterRemoteError,
    GitHubContentsAssetIdCounterStore,
)
from .counters import AssetIdCounterScope, AssetIdCounterState, AssetIdReservation


class AssetIdAllocationError(Exception):
    """Base class for Asset ID allocation failures."""


class AssetIdAllocationConflictError(AssetIdAllocationError):
    """The counter remained contended or ambiguous after bounded reconciliation."""


class AssetIdAllocator:
    """Coordinate counter-state persistence to allocate one durable Asset ID.

    The caller must serialize mutations through the project's single-writer
    queue. This class reconciles stale writes and ambiguous outcomes; it is
    not a distributed lock.
    """

    def __init__(
        self,
        store: GitHubContentsAssetIdCounterStore,
        *,
        max_attempts: int = 3,
        commit_message: str = "Reserve Asset ID serial",
    ) -> None:
        if store is None or not callable(getattr(store, "load", None)):
            raise ValueError("store must provide counter-state persistence methods")
        if not callable(getattr(store, "create", None)) or not callable(
            getattr(store, "update", None)
        ):
            raise ValueError("store must provide load, create and update methods")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if not isinstance(commit_message, str) or not commit_message.strip():
            raise ValueError("commit_message must be a non-empty string")
        self.store = store
        self.max_attempts = max_attempts
        self.commit_message = commit_message

    def reserve(
        self,
        scope: AssetIdCounterScope,
        *,
        operation_id: str,
        reserved_at: datetime,
    ) -> AssetIdReservation:
        """Persist and return one reservation, reconciling uncertain writes."""
        if not isinstance(scope, AssetIdCounterScope):
            raise ValueError("scope must be an AssetIdCounterScope")
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        if not isinstance(reserved_at, datetime) or reserved_at.tzinfo is None or reserved_at.utcoffset() is None:
            raise ValueError("reserved_at must be a timezone-aware datetime")

        last_error: Exception | None = None
        for _ in range(self.max_attempts):
            loaded = self.store.load(scope)
            if loaded is None:
                current = AssetIdCounterState(scope=scope)
                expected_sha = None
            else:
                current = loaded.state
                expected_sha = loaded.blob_sha
                if current.scope != scope:
                    raise ValueError("loaded counter state does not match requested scope")

            updated, reservation = current.reserve(
                operation_id, reserved_at=reserved_at
            )
            if updated is current:
                return reservation

            try:
                if expected_sha is None:
                    self.store.create(updated, message=self.commit_message)
                else:
                    self.store.update(
                        updated, expected_sha=expected_sha,
                        message=self.commit_message,
                    )
                return reservation
            except (CounterAlreadyExistsError, CounterConflictError, CounterRemoteError) as exc:
                # A conflict means the snapshot is stale. A remote error may
                # mean the write committed but its response was lost. In both
                # cases, reload on the next attempt and check operation_id.
                last_error = exc

        raise AssetIdAllocationConflictError(
            "could not confirm an Asset ID reservation after bounded reconciliation"
        ) from last_error
