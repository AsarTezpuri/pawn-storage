# Binary Object Store Contract

**Status:** Design contract; no binary provider implementation is enabled.

## Purpose

Define the narrow boundary between the reusable storage engine and a binary object repository. Registry documents, operation envelopes and audit events remain separate control-plane records. Binary bytes are not stored in the JSON registry.

## Required operations

A future injected binary-store implementation must expose equivalent semantics for:

- **Create:** accept a repository-relative destination and a byte stream; refuse silent overwrite.
- **Inspect:** return whether the object exists and, when available, its verified byte length and provider checksum/metadata.
- **Read:** return the stored byte stream for independent verification.
- **Delete:** delete only the exact object identity selected by a previously authorized lifecycle operation.
- **Capabilities:** declare whether create/delete are conditional, whether reads are strongly consistent, and which checksum algorithms are native.

The engine must calculate SHA-256 and byte length from the actual stream. Provider ETags are not assumed to be SHA-256.

## Upload checkpoint protocol

1. Persist a prepared operation envelope and reserve quota before accepting the write.
2. Record remote-start intent before the first non-idempotent remote request.
3. Upload with create-only semantics where supported.
4. Inspect or read back the exact destination; independently verify byte length and SHA-256.
5. Commit the authoritative registry record with compare-and-swap.
6. Append the immutable audit event.
7. Settle the quota reservation only after the authoritative outcome is known.

The operation envelope is evidence of progress, not a transaction across these systems.

## Ambiguous outcomes

A timeout after upload does not prove failure. Do not blindly repeat the upload or select a new destination. Mark the operation reconciliation-required and inspect the exact destination, registry record and audit event. Resume only from a consistent evidence prefix. If evidence is incomplete or contradictory, leave the operation blocked for an authorized host decision.

A retry is safe only when the provider's documented conditional-write/idempotency semantics and the observed state prove that no side effect occurred.

## Path and identity rules

- The caller supplies a canonical repository-relative POSIX path; reject absolute paths, traversal, backslashes, NUL and reserved metadata paths.
- The operation ID is stable across the entire logical upload attempt.
- The asset ID is allocated once and is never reused, even if an upload is abandoned.
- The binary object path, preview path, registry record and audit evidence must be correlated by the same operation ID.
- A preview is a separate object with its own measured byte length; it counts toward logical quota.

## Security boundary

The engine receives an already-authenticated transport from the consuming project's trusted host process. It does not discover credentials, store tokens, authorize users, expose privileged dashboard actions or permit arbitrary caller-selected repositories. The host must validate actor identity, project registration, allowed paths, quota admission and operation scope before mutation.

## Explicit non-goals

This contract does not implement a provider adapter, upload client, streaming transport, distributed lock, multi-document transaction, background reconciler or production workflow. GitHub Contents API remains the current JSON control-plane persistence mechanism; it is not treated as a general binary object-store abstraction.

## Acceptance gates before implementation

- Choose the binary repository and document its consistency and conditional-write guarantees.
- Add deterministic fake-provider tests for create-only behavior, partial writes, read-back verification, timeout-after-commit and delete ambiguity.
- Prove quota reservation and operation-envelope ordering under a single authoritative host process.
- Define a controlled non-production fixture and explicit cleanup approval.
- Keep production writes disabled until trusted host-process identity and authorization are reviewed.
