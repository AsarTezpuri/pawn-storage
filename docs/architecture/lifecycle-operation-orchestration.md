# Trusted-host lifecycle operation orchestration

**Status:** Implementation design baseline; not a production authorization.
**Scope:** Connect existing lifecycle object execution, registry transition, operation-envelope, and audit primitives without weakening their independent safety checks.

## 1. Design goal

A lifecycle request must be one durable, idempotent logical operation even though GitHub stores binaries, registry records, operation envelopes, and audit events as separate files. The orchestration layer must persist intent before side effects, verify each remote object, commit the registry only after all required objects reach the target state, and append the final audit event after the registry commit.

This is not a distributed transaction. It is a recoverable sequence of independently committed steps.

## 2. Required dependencies

The coordinator is constructed with injected interfaces for:
- An authoritative AssetRecord store using blob-SHA compare-and-swap.
- An OperationEnvelope store using create-only operation IDs and blob-SHA compare-and-swap.
- A LifecycleObjectExecutor backed by a provider adapter.
- An immutable audit-event appender with exact event-ID replay checks.
- A complete dependency-graph loader.
- A registered-creator approval verifier for permanent deletion.
- A trusted-host actor authenticator.
- A per-project mutation lease held across the complete logical operation.

No transport, token, actor identity, approval verifier, or provider is constructed from untrusted request text.

## 3. Request identity and idempotency

Before any remote side effect:
1. Load the authoritative asset record and capture its revision, status, original/preview paths, sizes, and SHA-256 values.
2. Validate the requested transition and the complete dependency graph.
3. Authenticate the actor through the injected host authenticator.
4. For permanent deletion, verify a separate approval bound to the registered creator, project, Asset ID, operation ID, and exact transition.
5. Build typed LifecycleOperationEvidence and its canonical request fingerprint. The fingerprint binds project ID, operation ID, Asset ID, transition, expected asset revision, reason, approval payload, and optional frozen bulk-manifest binding. Mutable remote outcomes are excluded.
6. Create the prepared operation envelope with the exact typed intent.

For an existing operation ID:
- An identical fingerprint resumes/reconciles the same operation.
- A different fingerprint is rejected as an idempotency conflict.
- A completed audit_committed operation returns its stored result without re-running provider actions.
- A reconciliation_required operation must pass evidence-based reconciliation before any new mutation.

## 4. Checkpoint sequence

prepared → remote_started → remote_verified → registry_committed → audit_committed

Each checkpoint is a separate CAS update to the same operation envelope and carries a new evidence reference.

### Remote action
- Persist remote_started before calling the provider.
- Move original and preview independently through copy → destination read-back size/SHA-256 verification → conditional source delete → authenticated exact source-absence proof.
- For permanent deletion, conditionally delete each stored object by expected SHA-256 and obtain typed role/path-bound absence proof.
- For no preview, record intentionally_absent; do not fabricate a provider object.
- Persist both object outcomes together in typed lifecycle evidence before advancing to remote_verified.

### Registry commit
- Commit only after every applicable object is verified.
- Recheck the complete dependency graph and target record under the project mutation lease.
- Use the captured expected revision/blob SHA and reject stale lifecycle state.
- For permanent deletion, write the tombstone only after all stored objects are absent.
- Persist registry_committed only after the authoritative record write is confirmed.

### Audit commit
- Append the final immutable event with stable event ID and operation ID.
- Persist audit_committed only after the audit append is confirmed.
- If audit append is uncertain after registry commit, never roll back the registry and never repeat the binary operation. Reconcile the exact event ID/payload, then advance the envelope.

## 5. Partial and uncertain outcomes

- Original and preview are one logical lifecycle unit.
- If one object succeeds and another fails or becomes uncertain, preserve per-object evidence, set the operation envelope to reconciliation_required, and leave the registry at its prior status.
- A provider timeout, permission error, rate limit, or generic failed request is not proof of absence.
- Never repeat a destructive provider call solely because a later registry, envelope, or audit write timed out.
- Recovery inspects source and destination state and uses the idempotent object executor. Unknown state blocks further lifecycle changes for that asset.
- An operation must not claim remote_verified, registry_committed, or audit_committed unless the corresponding evidence and authoritative document state support that checkpoint.

## 6. Concurrency boundary

ProjectMutationQueue is process-local. The initial trusted-host deployment must run one authoritative mutation process per project and hold its project lease across the complete lifecycle operation. GitHub blob-SHA CAS remains mandatory as a second line of conflict detection.

A multi-process or multi-host deployment is prohibited until a distributed coordination mechanism and its failure semantics are implemented and tested. The process-local queue must never be described as a distributed lock.

## 7. Bulk operations

Bulk/date-scoped operations are orchestrations of independent per-asset operations bound to one immutable frozen manifest. Each asset receives its own operation ID, approval (if deletion), checkpoint sequence, and evidence. The bulk-result store records every target outcome and derives aggregate success/partial/failure. No atomicity is claimed.

## 8. Implementation order

1. Add a typed trusted-host actor/authentication context and fail-closed tests.
2. Add a lifecycle operation coordinator that persists prepared before provider calls and advances the durable envelope one checkpoint at a time.
3. Integrate move/delete execution with original/preview evidence and partial-outcome handling.
4. Integrate registry CAS and immutable audit append, including ambiguous-write recovery.
5. Add deterministic end-to-end tests using simulated binary, registry, operation-envelope, and audit stores.
6. Test replay with same/different fingerprints, concurrent requests, partial object moves/deletes, ambiguous provider writes, registry conflicts, and audit append uncertainty.
7. Only after these tests pass, review the trusted-host deployment boundary. Do not use production credentials or initialize ResourceMason-TS production state as part of this milestone.

## 9. Explicit non-goals

This design does not authorize live provider calls, production asset movement/deletion, project registration, bulk execution, TaleSmith integration, or multi-host deployment. It does not claim atomic transactions or cryptographic actor authentication without a concrete injected host verifier.
