# pawn-storage

**pawn-storage** is a reusable, project-agnostic asset storage engine core. It serves independently registered projects while keeping project-specific assets, registries, catalogues, and policy in each project's own repository.

The current implementation includes durable operation envelopes, trusted-host actor-context contracts, a recoverable lifecycle coordinator, binary integrity verification, registry compare-and-swap, dependency-aware deletion checks, replay-safe audit append, and an end-to-end quota-reserved upload coordinator. Upload sequencing and recovery boundaries are documented in [`docs/architecture/asset-upload-pipeline.md`](docs/architecture/asset-upload-pipeline.md). The live implementation checklist is maintained in [`plans`](plans).

## Responsibilities

- Canonical asset IDs and durable allocation counters.
- Project registration and authoritative asset-record persistence.
- GitHub-backed binary objects with size/SHA-256 verification.
- Quota measurement, reservations, and admission checks.
- Dependency-aware lifecycle rules, creator approval, and typed remote-absence evidence.
- Trusted-host actor context and recoverable lifecycle orchestration across binary objects, registry records, and audit events.
- Revisioned operation envelopes, immutable audit events, and reconciliation primitives.

## Repository boundary

- **pawn-storage:** reusable storage engine and host-facing contracts.
- **TS-assets:** TaleSmith-specific assets, registry, metadata, and evidence.
- **TaleSmith:** application workflows and user-facing behaviour.

The engine must not hardcode TaleSmith catalogues or production asset data.

## Safety model

The package uses injected authenticated transports; it does not store or manage credentials. Unit tests use deterministic in-memory or simulated providers. GitHub Contents compare-and-swap protects individual document writes but is not a distributed lock or a transaction across binary objects, registry records, quota ledgers, operation envelopes, and audit events.

Lifecycle orchestration is implemented as a recoverable sequence, not a distributed transaction. The process-local project mutation queue serializes operations only within one process; the initial deployment must enforce one authoritative writer per project. Registry CAS conflicts and ambiguous provider outcomes are gated for reconciliation, and audit retries reuse a stable event ID. The remaining production blockers include broader recovery coverage, a concrete trusted-host proof adapter, secure runtime configuration, upload/retrieval and quota integration, and an operational single-writer boundary. Production use remains disabled until those gates are reviewed and validated.

No production registration, assets, or registry state are created by installing or testing this package.

## Development

Requires Python 3.11 or newer.

```bash
python -m pip install -e ".[test]"
pytest
```

CI runs the test suite on pushes and pull requests. Lifecycle and upload orchestration tests use in-memory/simulated stores; no production credentials or live asset operations are required.
