"""Quota-first orchestration for GitHub-backed binary uploads.

This service reserves quota before any remote write and only settles the
reservation after exact remote size/hash verification. Ambiguous outcomes
remain reserved until inspected and reconciled.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from .binary_store import (
    BinaryObjectEvidence, BinaryObjectNotFoundError, BinaryObjectRemoteError,
    GitHubContentsBinaryObjectStore,
)
from .quota_admission import MeasuredUsageSnapshot, QuotaAdmissionResult, QuotaAdmissionService
from .quota_reservations import QuotaReservationStatus


class UploadReconciliationRequiredError(Exception):
    """Remote or quota outcome is uncertain; retain the reservation and reconcile."""


@dataclass(frozen=True, slots=True)
class BinaryUploadReceipt:
    operation_id: str
    evidence: BinaryObjectEvidence
    admission: QuotaAdmissionResult
    recovered_after_ambiguous_response: bool


class QuotaAwareBinaryUploadService:
    """Coordinate durable quota reservation and a create-only binary store.

    The quota service's per-project mutation guard serializes ledger changes.
    The durable reservation protects quota while the remote upload is in flight;
    this class does not claim cross-process locking or a multi-document transaction.
    """

    def __init__(
        self, quota_admission: QuotaAdmissionService,
        binary_store: GitHubContentsBinaryObjectStore, *,
        clock: Callable[[], datetime],
    ) -> None:
        if not isinstance(quota_admission, QuotaAdmissionService):
            raise ValueError("quota_admission must be a QuotaAdmissionService")
        if binary_store is None or not all(
            callable(getattr(binary_store, name, None)) for name in ("create", "inspect")
        ):
            raise ValueError("binary_store must provide create and inspect")
        if not callable(clock):
            raise ValueError("clock must be a callable returning timezone-aware datetimes")
        self.quota_admission = quota_admission
        self.binary_store = binary_store
        self.clock = clock

    def upload(
        self, operation_id: str, path: str, content: bytes, *,
        snapshot: MeasuredUsageSnapshot, message: str,
    ) -> BinaryUploadReceipt:
        if not isinstance(content, bytes) or not content:
            raise ValueError("content must be non-empty bytes")
        reserved_at = self.clock()
        admission = self.quota_admission.admit(
            operation_id, len(content), snapshot=snapshot, now=reserved_at,
        )
        expected_hash = hashlib.sha256(content).hexdigest()
        recovered = False
        try:
            evidence = self.binary_store.create(path, content, message=message)
        except BinaryObjectRemoteError as original_error:
            try:
                evidence = self.binary_store.inspect(path)
            except BinaryObjectNotFoundError:
                self._resolve(
                    operation_id, QuotaReservationStatus.RELEASED,
                    f"remote-inspection:not-found:{path}",
                )
                raise original_error
            except Exception as inspect_error:
                self._mark_reconciliation_required(operation_id)
                raise UploadReconciliationRequiredError(
                    "upload response and remote inspection are inconclusive; quota remains reserved"
                ) from inspect_error
            if evidence.size_bytes != len(content) or evidence.sha256 != expected_hash:
                self._mark_reconciliation_required(operation_id)
                raise UploadReconciliationRequiredError(
                    "remote object differs from requested bytes; quota remains reserved"
                ) from original_error
            recovered = True
        except Exception as original_error:
            # A path conflict or verification error is not proof that this
            # operation's bytes were safely committed or absent.
            self._mark_reconciliation_required(operation_id)
            raise UploadReconciliationRequiredError(
                "binary operation did not produce a confirmed receipt; quota remains reserved"
            ) from original_error

        if evidence.size_bytes != len(content) or evidence.sha256 != expected_hash:
            self._mark_reconciliation_required(operation_id)
            raise UploadReconciliationRequiredError(
                "binary store returned mismatched verification evidence; quota remains reserved"
            )
        try:
            self._resolve(
                operation_id, QuotaReservationStatus.COMMITTED,
                f"remote-object:{path}:sha256:{evidence.sha256}",
            )
        except Exception as exc:
            raise UploadReconciliationRequiredError(
                "remote object is verified but quota settlement is unconfirmed; reconcile before retry"
            ) from exc
        return BinaryUploadReceipt(operation_id, evidence, admission, recovered)

    def _resolve(
        self, operation_id: str, outcome: QuotaReservationStatus, evidence: str,
    ) -> None:
        store = self.quota_admission.store
        with self.quota_admission.mutation_guard:
            stored = store.load()
            if stored is None:
                raise UploadReconciliationRequiredError("quota ledger disappeared during upload")
            updated = stored.ledger.resolve(
                operation_id, outcome=outcome, resolved_at=self.clock(), evidence=evidence,
            )
            if updated != stored.ledger:
                store.update(
                    updated, expected_sha=stored.blob_sha,
                    message="Resolve project quota upload reservation",
                )

    def _mark_reconciliation_required(self, operation_id: str) -> None:
        store = self.quota_admission.store
        with self.quota_admission.mutation_guard:
            stored = store.load()
            if stored is None:
                raise UploadReconciliationRequiredError("quota ledger disappeared during reconciliation")
            updated = stored.ledger.mark_reconciliation_required(operation_id)
            if updated != stored.ledger:
                store.update(
                    updated, expected_sha=stored.blob_sha,
                    message="Flag ambiguous binary upload for reconciliation",
                )
