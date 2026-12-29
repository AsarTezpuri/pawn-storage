# Lifecycle audit and reconciliation contract

**Status:** Contract clarification; no new runtime behavior is implied.

## Authority

The asset registry remains the sole authority for an asset's current status, paths, revision and metadata. Audit events are immutable evidence of operations and outcomes; they are not a replacement registry and must never be replayed as if they were authoritative current state.

## Required event coverage

| Transition | Event type | Outcome |
|---|---|---|
| Active to Trash | asset.lifecycle.trash | verified only after both original and preview moves are verified and the registry transition is committed |
| Trash to Active | asset.lifecycle.restore | verified only after all required restored paths are verified and the registry transition is committed |
| Trash to Permanently Deleted | asset.lifecycle.permanent-delete | verified only after creator approval, dependency checks, and remote absence of every stored file are verified and the tombstone is committed |

Rejected requests and unresolved remote outcomes may be recorded as separate event types, but must not be represented as successful transitions.

## Ordering and partial failure

The current lifecycle coordinator and audit store are separate primitives. They do not yet provide one atomic transaction across registry and audit files. Until an explicit coordinator is implemented:

1. Perform and verify the remote binary operation.
2. Commit the registry transition using the expected blob SHA.
3. Append an immutable audit event with a stable event ID and the same operation ID.
4. If audit append fails after the registry commit, report an audit-reconciliation requirement; do not roll back the committed registry or repeat the binary operation.
5. Reconcile by reading the authoritative registry and checking for the exact immutable event before retrying the append.

A stable event ID must be reused for retries of the same logical event. The audit store accepts an existing ID only when the full event document matches exactly; a different payload is a collision requiring review.

## Event identity and evidence

- operation_id identifies the logical lifecycle operation and remains stable across retries.
- event_id identifies one immutable event document and remains stable across retries of that event.
- actor_id identifies the authenticated actor supplied by the trusted host process; caller-provided text alone is not authentication.
- evidence_references must identify the dependency review, creator approval, verified file operation, or other evidence actually checked.
- Event timestamps are timezone-aware and serialized in UTC.
- Summaries must avoid embedding secrets or unnecessary creator source content.

## Known limitations

The current queue is process-local, not a distributed lock. The audit store is append-only and idempotent per event ID, but does not create an atomic multi-document transaction or a durable outbox. Production multi-process mutation requires one authoritative host process or an external coordination mechanism. No production audit events are created by this contract document.


## Approved dependency graph enforcement

Lifecycle transitions require a freshly loaded, complete project dependency
snapshot. Dependency kinds are restricted to blocking, informational, and
external. Blocking references must resolve to an Asset ID in the same project.
Informational and external references do not create local blocking edges.
Active and Trash dependents block every lifecycle transition of the referenced
asset. Any blocking cycle marks its entire connected component unsafe and
blocks automated lifecycle changes there. The coordinator fails closed if the
dependency snapshot cannot be loaded or if the target record in that snapshot
does not match the current authoritative record. No dependency cascade is
performed.


## Registered creator approval enforcement

Permanent deletion accepts no approval ID or boolean from the caller. The
trusted host supplies a structured approval bound to one project, Asset ID,
operation ID, and the Trash → Permanently Deleted transition. The verifier
requires the approval identity to equal the creator identity in immutable
project registration and delegates proof authentication to an injected trusted
host verifier. Rejections, identity mismatches, future timestamps, proof
failures, and missing creator registration fail closed. Delegation and blanket
bulk approval are not supported. Approval proof and remote-absence evidence
must remain distinct evidence references.


## Durable lifecycle operation coordinator

`LifecycleOperationCoordinator` is the single-asset orchestration boundary.
It persists a prepared operation before dependency/approval checks, records
those checks, persists `remote_started` before provider calls, verifies
original and preview as one logical unit, then commits the registry and audit
in order. Partial or uncertain remote outcomes become
`reconciliation_required`; the registry is not advanced. A replay with the
same operation ID and fingerprint resumes only from a durable checkpoint.
A replay after `remote_started` never repeats destructive calls blindly.
The request reason is persisted and included in the SHA-256 request
fingerprint. A shared project mutation queue serializes operations in the
trusted host, while provider/registry/operation writes use compare-and-swap.
