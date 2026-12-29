# Durable operation envelopes and reconciliation

**Status:** Revisioned persistence primitive available; trusted host orchestration remains gated.

## Record contract

Each logical mutation has one stable, opaque `operation_id` and one
project-scoped envelope at `operations/envelopes/{operation_id}.json`. The envelope
records the operation type, host-supplied actor identifier, creation/update
timestamps, monotonic revision, current checkpoint and unique evidence
references.

The checkpoint sequence is:

`prepared → remote_started → remote_verified → registry_committed → audit_committed`

A caller must persist the prepared envelope before beginning external side
effects. Every advance writes a new immutable value at revision +1 and requires
a new evidence reference. Skipping a checkpoint is rejected by the domain
model.

## Compare-and-swap persistence

The GitHub Contents store creates the initial envelope without overwriting an
existing operation ID. Updates require the exact blob SHA returned by the
previous read/write. A stale SHA is a conflict; callers must reload and
reconcile rather than blindly retrying a later state.

If a transport fails after GitHub may have committed, the store reloads the
envelope and compares its complete canonical content. An identical value is
treated as success; a different value is a conflict. This resolves an
ambiguous single-file write, not a multi-document transaction.

## Reconciliation

An uncertain operation can be marked `reconciliation_required` with its own
evidence reference. A trusted reconciler must inspect the remote binary,
authoritative registry and audit event, then select the highest checkpoint
actually supported by evidence and persist that checkpoint with a new
reference. The primitive does not infer success from an HTTP timeout or from
one repository document alone.

Never repeat a binary upload, move or delete merely because a registry or audit
write timed out. Never roll back a verified registry commit because audit
append failed. Keep the quota reservation held while outcome remains uncertain.

## Explicit limitations

- The envelope is durable per-file state, not an atomic transaction across
  binary content, registry, quota ledger and audit log.
- GitHub Contents API compare-and-swap is not a distributed project lock.
- The store does not authenticate actors, authorize operation types, execute
  file operations, or run a reconciler.
- Production orchestration remains disabled until a trusted single-writer host
  boundary and authorization policy are designed and tested.


## Lifecycle evidence payload

Lifecycle operation envelopes carry a typed lifecycle evidence payload containing the exact transition, expected asset revision, non-empty immutable operation reason (maximum 1024 characters), SHA-256 request fingerprint, optional per-asset creator approval, original/preview object evidence, and optional frozen bulk-manifest binding. The fingerprint is SHA-256 over canonical UTF-8 JSON (sorted keys, compact separators, Unicode preserved) of project ID, operation ID, Asset ID, transition, expected asset revision, reason, approval payload, and bulk-manifest binding; mutable remote-object outcomes are excluded. The payload is serialized into the same durable envelope and advances under the envelope's compare-and-swap revision. Generic non-lifecycle operation envelopes cannot carry lifecycle evidence.
