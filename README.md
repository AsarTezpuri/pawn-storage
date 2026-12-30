# pawn-storage

**pawn-storage** is a reusable, project-agnostic asset storage engine core. It serves independently registered projects while keeping project-specific assets, registries, catalogues, and policy in each project's own repository.

The current implementation includes durable operation envelopes, trusted-host actor-context contracts, a lifecycle coordinator with durable checkpoints and selected failure-recovery paths, binary integrity verification, registry compare-and-swap, dependency-aware deletion checks, replay-safe audit append, and an end-to-end quota-reserved upload coordinator with deterministic project-unique stored filenames. Upload sequencing and recovery boundaries are documented in [`docs/architecture/asset-upload-pipeline.md`](docs/architecture/asset-upload-pipeline.md). The live implementation checklist is maintained in [`plans`](plans). The current module responsibilities are mapped in [`docs/architecture/package-map.md`](docs/architecture/package-map.md). The initial deployment and recovery preparation checklist is in [`docs/operations/initial-deployment-runbook.md`](docs/operations/initial-deployment-runbook.md); it records pending gates and does not authorize production initialization.

## Responsibilities

- Canonical asset IDs and durable allocation counters.
- Project registration and authoritative asset-record persistence.
- Authenticated GitHub Contents HTTP transport and GitHub-backed binary objects with size/SHA-256 verification.
- Quota measurement, reservations, and admission checks.
- Dependency-aware lifecycle rules, creator approval, and typed remote-absence evidence.
- Trusted-host actor context and checkpointed lifecycle orchestration across binary objects, registry records, and audit events; automatic recovery is limited to explicitly covered failure paths.
- Revisioned operation envelopes, immutable audit events, and reconciliation primitives.

## Repository boundary

- **pawn-storage:** reusable storage engine and host-facing contracts.
- **Project asset repository:** each registered project/user-specific repository holds that project's binaries, registry, metadata, and evidence. `TS-assets` is the current TaleSmith-owned instance, not a hard-coded engine dependency.
- **TaleSmith:** application workflows and user-facing behaviour. Its distribution installer is responsible for creating and registering an independent asset repository for each user/fork. Recipients should not need to fork or manually edit the original `TS-assets` repository; this installer integration remains pending.

The engine must not hardcode TaleSmith catalogues, a shared asset repository, or production asset data.

## Safety model

The package uses injected authenticated transports; it does not store or manage credentials. `GitHubContentsHTTPTransport` provides a standard-library HTTPS implementation with per-request token-provider injection, strict API-host validation, redirect rejection, and no automatic retries. See [`docs/architecture/github-contents-transport.md`](docs/architecture/github-contents-transport.md) for the runtime credential and recovery contract. Unit tests use deterministic in-memory or simulated providers. GitHub Contents compare-and-swap protects individual document writes but is not a distributed lock or a transaction across binary objects, registry records, quota ledgers, operation envelopes, and audit events.

Lifecycle orchestration is implemented as a recoverable sequence, not a distributed transaction. The process-local project mutation queue serializes operations only within one process; the initial deployment must enforce one authoritative writer per project. Registry CAS conflicts and ambiguous provider outcomes are gated for reconciliation, and audit retries reuse a stable event ID. The HMAC assertion issuer/verifier and injected key/replay interfaces are implemented, but deployment-specific identity-provider token/session validation, concrete secret/replay persistence, factory wiring, credential provisioning/rotation and least-privilege verification remain open. Other production blockers include broader recovery coverage, controlled live-provider validation, and an operational single-writer boundary. Upload, verified retrieval, and quota-reserved upload orchestration exist at the engine-contract level; TaleSmith host integration remains pending. Production use remains disabled until those gates are reviewed and validated.

No production registration, assets, or registry state are created by installing or testing this package.

## Development

Requires Python 3.11 or newer.

```bash
python -m pip install -e ".[test]"
pytest
```

CI runs the test suite on pushes and pull requests. Lifecycle and upload orchestration tests use in-memory/simulated stores; no production credentials or live asset operations are required.
