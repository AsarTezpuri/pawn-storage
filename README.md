# pawn-storage

**pawn-storage** is a reusable, project-agnostic asset storage engine core. It is designed to serve multiple projects while keeping project-specific assets, registries, catalogues, and policy in each project's own repository.

## Responsibilities

- Canonical asset IDs and durable allocation counters.
- Project registration and authoritative asset-record persistence.
- GitHub-backed binary objects with size/SHA-256 verification.
- Quota measurement, reservations, and admission checks.
- Dependency-aware lifecycle rules, creator approval, and typed remote-absence evidence.
- Revisioned operation envelopes, immutable audit events, and reconciliation primitives.

## Repository boundary

- **pawn-storage:** reusable storage engine and host-facing contracts.
- **TS-assets:** TaleSmith-specific assets, registry, metadata, and evidence.
- **TaleSmith:** application workflows and user-facing behaviour.

The engine must not hardcode TaleSmith catalogues or production asset data.

## Safety model

The package uses injected authenticated transports; it does not store or manage credentials. Unit tests use deterministic in-memory or simulated providers. GitHub Contents compare-and-swap protects individual document writes but is not a distributed lock or a transaction across binary objects, registry records, quota ledgers, operation envelopes, and audit events.

Lifecycle object execution, registry transition, operation-envelope persistence, and audit append are currently separate primitives. The end-to-end trusted-host lifecycle orchestration is the next implementation milestone. Production use remains disabled until that coordinator, its recovery paths, and the host authentication/single-writer boundary are implemented and tested.

No production registration, assets, or registry state are created by installing or testing this package.

## Development

Requires Python 3.11 or newer.

```bash
python -m pip install -e ".[test]"
pytest
```

CI runs the test suite on pushes and pull requests. The test suite is designed to use simulated transports and does not require live repository credentials.
