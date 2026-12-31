# Package map

This is a navigation aid for the current `src/pawn_storage` package, not a promise that every adapter is production-wired. The Roadmap and execution tracker section in the repository-root README is the authoritative implementation and release-readiness tracker.

## Public package surface

- `__init__.py`: package exports and supported public entry points.

## Identity, project boundaries and authorization

- `project.py`: project registration and project-scoped configuration.
- `trusted_host.py`: trusted-host project resolution, repository pinning, authenticated lifecycle/upload entrypoints and the actor/project-bound production admission gate.
- `trusted_host_factory.py`: constructs the production inventory/quota adapters from the freshly resolved registration and can build a lifecycle entrypoint decorated with verified archive-before-delete.
- `host_auth.py`, `host_auth_hmac.py`, `host_auth_issuer.py`, `host_auth_key_provider.py`, `host_auth_security.py`: actor assertion contracts, HMAC verification/issuance, key lookup and composition.
- `github_assertion_replay.py`: durable one-time assertion replay claims.
- `github_token_provider.py`: callback adapter for deployment-owned GitHub token lookup.

## Asset identity, registry and persistence

- `asset_id.py`, `allocator.py`, `counters.py`, `counter_persistence.py`, `naming.py`: canonical asset IDs, allocation, counters and unique stored filenames.
- `registry.py`, `persistence.py`: authoritative asset records and persistence/CAS primitives.
- `audit.py`, `operation_envelope.py`, `reconciliation.py`: immutable audit events, durable operation checkpoints and reconciliation support.

## Binary storage, upload and retrieval

- `binary_store.py`: binary-store contracts and shared integrity expectations.
- `asset_archive.py`, `archive_deletion.py`: provider-read-back-verified ZIP export; exact archive bytes are durably reserved before new writes, committed only after verification, and uncertain outcomes remain reserved for reconciliation before permanent deletion.
- `github_transport.py`: authenticated GitHub Contents HTTP transport.
- `upload_pipeline.py`, `upload_orchestration.py`: quota-reserved upload workflow and higher-level upload coordination.
- `retrieval.py`: registry-bound, integrity-verified asset retrieval.

## Quota and admission

- `quota.py`, `quota_admission.py`, `quota_persistence.py`, `quota_reservations.py`, `repository_inventory.py`: quota accounting, durable admission, persistence and reservation settlement; `GitHubRepositoryInventoryLoader` derives all six measured storage categories from one complete authenticated Git tree and validated authoritative registry records.
- `production_admission.py`: full-run output estimation, pre-provider durable reservation, callback gating, and fail-closed completion/reconciliation.
- `TrustedHostProductionPipelineService` in `trusted_host.py`: binds the gate to the registered project, quota ledger and authenticated host actor before provider execution.
- `GitHubTrustedHostProductionPipelineFactory` in `trusted_host_factory.py`: binds the Git tree inventory and durable quota ledger to the same registration; its lifecycle builder shares that ledger and the coordinator binary backend with `ArchiveBeforeDeleteService`. Host credentials, a real single-writer queue lease and the production runner are still deployment-owned dependencies.

## Lifecycle, dependencies and serialization

- `lifecycle.py`, `lifecycle_objects.py`, `lifecycle_evidence.py`, `lifecycle_operation.py`: lifecycle rules, object grouping, remote evidence and recoverable lifecycle coordination.
- `dependency_graph.py`, `creator_approval.py`: dependency-aware destructive-action checks and creator approval.
- `lifecycle_audit.py`: lifecycle audit integration.
- `mutation_queue.py`: process-local FIFO project mutation serialization. It is not a distributed lock; initial deployment must enforce one authoritative writer per project.

## Important boundaries

- These modules are reusable engine code; project-specific asset catalogues, registries and evidence belong in the registered project's asset repository.
- Host identity-provider authentication, role/membership authorization and secret-manager implementation are deployment responsibilities.
- GitHub Contents compare-and-swap protects individual document writes; it does not create a transaction across binary objects, registry, quota, operation envelopes and audit events.
- A module's existence or passing unit tests does not by itself mean a production adapter is configured or a deployment gate is satisfied.
- For the authoritative implementation status, outstanding work and CI evidence, consult the [README roadmap](../../README.md#roadmap-and-execution-tracker). For the design rationale, consult [`architecture-baseline.md`](architecture-baseline.md).
