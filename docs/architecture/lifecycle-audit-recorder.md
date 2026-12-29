# Lifecycle audit recorder integration

**Status:** Runtime helper available; host integration remains gated.

## Ordering

The lifecycle coordinator verifies and commits the authoritative asset registry
record first. A trusted host then passes the resulting
`AssetLifecycleReceipt` to `record_lifecycle_audit`:

1. Verify the remote file move/delete and dependency/approval evidence.
2. Commit the guarded registry transition.
3. Append the immutable lifecycle event using the receipt's timestamp, actor
   and evidence reference.
4. Treat the operation as complete only after the audit append is verified.

The recorder supports Trash, restore and permanent-delete events. It does not
perform file operations, authenticate an actor, authorize a mutation, or change
the registry.

## Ambiguous audit outcomes

The caller must persist the logical `operation_id` and `event_id` in its
trusted operation envelope before beginning the transition. If the audit append
fails after the registry commit, do not roll back the registry and do not repeat
the binary operation. Reconcile the registry against the original receipt, then
retry the audit append with the exact same event and identifiers.

The GitHub Contents audit store verifies an existing event's complete content.
An identical event is idempotent; reusing an event ID for different content is a
conflict that requires operator review.

## Explicit limitations

The registry and audit event are separate Git commits, not one atomic
transaction. The recorder does not provide a durable outbox or cross-process
lock. The host must serialize project mutations and durably retain the
operation envelope. Until trusted host-process identity and authorization are
implemented, this helper must not be exposed as a browser/client action or used
to enable production lifecycle operations.
