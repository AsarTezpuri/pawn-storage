"""Hard quota preflight and durable reservation gate for production pipelines.

A pipeline callback is invoked only after its complete estimated output budget has
been reserved in the project's durable quota ledger. Uncertain pipeline outcomes
keep the reservation counted and require reconciliation; they are never auto-released.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Callable

from .quota import QuotaPolicy
from .quota_admission import (
    MeasuredUsageSnapshot, QuotaAdmissionResult, QuotaAdmissionService,
)
from .quota_persistence import QuotaLedgerConflictError, QuotaLedgerRemoteError
from .quota_reservations import QuotaReservationStatus

_SAFE_OPERATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")


class ProductionAdmissionError(RuntimeError):
    """Base class for production pipeline admission and settlement failures."""


class ProductionEstimateRequiredError(ProductionAdmissionError):
    """A complete positive output-size estimate is required before provider work."""


class ProductionPipelineAlreadyReservedError(ProductionAdmissionError):
    """An earlier run owns this operation reservation and must be reconciled."""


class ProductionPipelineReconciliationRequiredError(ProductionAdmissionError):
    """A pipeline or quota settlement outcome remains uncertain."""


class ProductionQuotaSettlementError(ProductionAdmissionError):
    """A durable reservation could not be resolved or confirmed."""


@dataclass(frozen=True, slots=True)
class ProductionOutputEstimate:
    """Worst-case stored bytes required by the complete production run."""

    asset_bytes: int
    preview_bytes: int
    metadata_bytes: int
    final_video_bytes: int

    def __post_init__(self) -> None:
        values = {
            "asset_bytes": self.asset_bytes,
            "preview_bytes": self.preview_bytes,
            "metadata_bytes": self.metadata_bytes,
            "final_video_bytes": self.final_video_bytes,
        }
        for name, value in values.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer byte estimate")
        if self.total_bytes <= 0:
            raise ProductionEstimateRequiredError(
                "a positive estimate covering assets, previews, metadata and final video is required"
            )

    @property
    def total_bytes(self) -> int:
        return (
            self.asset_bytes + self.preview_bytes
            + self.metadata_bytes + self.final_video_bytes
        )


@dataclass(frozen=True, slots=True)
class ProductionPipelineCompletion:
    """Evidence returned only after all generated outputs are stored and verified."""

    stored_bytes: int
    evidence_reference: str

    def __post_init__(self) -> None:
        if isinstance(self.stored_bytes, bool) or not isinstance(self.stored_bytes, int) or self.stored_bytes <= 0:
            raise ValueError("stored_bytes must be a positive integer")
        if not isinstance(self.evidence_reference, str) or not self.evidence_reference.strip():
            raise ValueError("evidence_reference must be non-empty")


@dataclass(frozen=True, slots=True)
class ProductionPipelineReceipt:
    operation_id: str
    estimate: ProductionOutputEstimate
    admission: QuotaAdmissionResult
    completion: ProductionPipelineCompletion
    result: object


class ProductionPipelineAdmissionService:
    """Reserve full production output capacity before invoking any pipeline callback.

    The injected QuotaAdmissionService persists the reservation under its
    per-project mutation guard. A successful callback must return verified stored
    byte evidence; failures and over-estimates remain counted for reconciliation.
    """

    def __init__(
        self,
        quota_admission: QuotaAdmissionService,
        *,
        max_settlement_attempts: int = 3,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(quota_admission, QuotaAdmissionService):
            raise ValueError("quota_admission must be a QuotaAdmissionService")
        if isinstance(max_settlement_attempts, bool) or not isinstance(max_settlement_attempts, int) or max_settlement_attempts < 1:
            raise ValueError("max_settlement_attempts must be a positive integer")
        self.quota_admission = quota_admission
        self.max_settlement_attempts = max_settlement_attempts
        if clock is not None and not callable(clock):
            raise ValueError("clock must be callable")
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.project_id = quota_admission.store.project_id
        self.policy: QuotaPolicy = quota_admission.policy

    def execute(
        self,
        operation_id: str,
        *,
        estimate: ProductionOutputEstimate | None,
        snapshot: MeasuredUsageSnapshot | None,
        now: datetime,
        run_pipeline: Callable[[QuotaAdmissionResult], object],
    ) -> ProductionPipelineReceipt:
        if not isinstance(operation_id, str) or not _SAFE_OPERATION_ID.fullmatch(operation_id):
            raise ValueError("operation_id must be an 8-128 character safe identifier")
        if not isinstance(estimate, ProductionOutputEstimate):
            raise ProductionEstimateRequiredError(
                "complete output estimates are required before any generation or rendering starts"
            )
        if snapshot is None or not isinstance(snapshot, MeasuredUsageSnapshot):
            raise ProductionEstimateRequiredError(
                "a verified inventory snapshot is required before any generation or rendering starts"
            )
        if not callable(run_pipeline):
            raise ValueError("run_pipeline must be callable")

        # This durable reservation is the production admission lock. The callback
        # cannot run until QuotaAdmissionService confirms the ledger write.
        admission = self.quota_admission.admit(
            operation_id, estimate.total_bytes, snapshot=snapshot, now=now,
        )
        if admission.already_reserved:
            raise ProductionPipelineAlreadyReservedError(
                "this operation already has an unresolved reservation; reconcile before retrying the pipeline"
            )

        try:
            result = run_pipeline(admission)
        except Exception as exc:
            try:
                self._resolve(
                    operation_id,
                    QuotaReservationStatus.RECONCILIATION_REQUIRED,
                    evidence=f"pipeline-outcome-uncertain:{operation_id}",
                    resolved_at=self._settlement_time(now),
                )
            except Exception as settlement_error:
                raise ProductionPipelineReconciliationRequiredError(
                    "pipeline failed and its reservation settlement is unconfirmed; capacity remains blocked"
                ) from settlement_error
            raise ProductionPipelineReconciliationRequiredError(
                "pipeline failed after admission; reservation remains counted pending reconciliation"
            ) from exc

        if not isinstance(result, tuple) or len(result) != 2 or not isinstance(result[1], ProductionPipelineCompletion):
            try:
                self._resolve(
                    operation_id,
                    QuotaReservationStatus.RECONCILIATION_REQUIRED,
                    evidence=f"pipeline-completion-evidence-invalid:{operation_id}",
                    resolved_at=self._settlement_time(now),
                )
            except Exception:
                pass
            raise ProductionPipelineReconciliationRequiredError(
                "pipeline did not return verified stored-byte completion evidence; reservation remains counted"
            )
        pipeline_result, completion = result
        if completion.stored_bytes > estimate.total_bytes:
            try:
                self._resolve(
                    operation_id,
                    QuotaReservationStatus.RECONCILIATION_REQUIRED,
                    evidence=f"pipeline-exceeded-reservation:{operation_id}",
                    resolved_at=self._settlement_time(now),
                )
            except Exception:
                pass
            raise ProductionPipelineReconciliationRequiredError(
                "actual stored output exceeded its reserved estimate; block further writes and reconcile"
            )

        try:
            self._resolve(
                operation_id, QuotaReservationStatus.COMMITTED,
                evidence=completion.evidence_reference, resolved_at=self._settlement_time(now),
            )
        except Exception as exc:
            raise ProductionPipelineReconciliationRequiredError(
                "outputs were stored but durable quota commitment is unconfirmed; reservation remains counted"
            ) from exc
        return ProductionPipelineReceipt(
            operation_id=operation_id, estimate=estimate,
            admission=admission, completion=completion, result=pipeline_result,
        )

    def _settlement_time(self, started_at: datetime) -> datetime:
        settled_at = self.clock()
        if not isinstance(settled_at, datetime) or settled_at.tzinfo is None or settled_at.utcoffset() is None:
            raise ProductionQuotaSettlementError("production clock must return a timezone-aware datetime")
        if settled_at < started_at:
            raise ProductionQuotaSettlementError("production settlement time cannot precede admission")
        return settled_at

    def _resolve(
        self,
        operation_id: str,
        outcome: QuotaReservationStatus,
        *,
        evidence: str,
        resolved_at: datetime,
    ) -> None:
        store = self.quota_admission.store
        last_error: Exception | None = None
        with self.quota_admission.mutation_guard:
            for _ in range(self.max_settlement_attempts):
                stored = store.load()
                if stored is None:
                    raise ProductionQuotaSettlementError("durable quota ledger is missing")
                current = next(
                    (item for item in stored.ledger.reservations if item.operation_id == operation_id),
                    None,
                )
                if current is None:
                    raise ProductionQuotaSettlementError("production reservation is missing from the ledger")
                if current.status == outcome:
                    if outcome in {QuotaReservationStatus.COMMITTED, QuotaReservationStatus.RELEASED} and current.resolution_evidence != evidence:
                        raise ProductionQuotaSettlementError("reservation was resolved with different evidence")
                    return
                if current.status not in {
                    QuotaReservationStatus.RESERVED,
                    QuotaReservationStatus.RECONCILIATION_REQUIRED,
                }:
                    raise ProductionQuotaSettlementError("reservation has already been resolved differently")
                if outcome is QuotaReservationStatus.RECONCILIATION_REQUIRED:
                    updated = stored.ledger.mark_reconciliation_required(operation_id)
                else:
                    updated = stored.ledger.resolve(
                        operation_id, outcome=outcome, resolved_at=resolved_at,
                        evidence=evidence,
                    )
                if updated == stored.ledger:
                    return
                try:
                    store.update(
                        updated, expected_sha=stored.blob_sha,
                        message=f"Resolve production quota reservation: {operation_id}",
                    )
                    return
                except (QuotaLedgerConflictError, QuotaLedgerRemoteError) as exc:
                    last_error = exc
                    continue
        raise ProductionQuotaSettlementError(
            "could not confirm production reservation settlement after bounded read-back retries"
        ) from last_error
