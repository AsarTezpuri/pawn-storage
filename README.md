# StorageMason-TS

**StorageMason-TS** is a reusable, project-agnostic asset storage engine core. It serves independently registered projects while keeping project-specific assets, registries, catalogues, and policy in each project's own repository.

The current implementation includes durable operation envelopes, trusted-host actor-context contracts, a lifecycle coordinator with durable checkpoints and selected failure-recovery paths, binary integrity verification, registry compare-and-swap, dependency-aware deletion checks, replay-safe audit append, and an end-to-end quota-reserved upload coordinator with deterministic project-unique stored filenames. Upload sequencing and recovery boundaries are documented in [`docs/architecture/asset-upload-pipeline.md`](docs/architecture/asset-upload-pipeline.md). The complete approved roadmap, execution checklist, milestone history, and release-readiness gates are maintained in this README under [Roadmap and execution tracker](#roadmap-and-execution-tracker). The current module responsibilities are mapped in [`docs/architecture/package-map.md`](docs/architecture/package-map.md). The initial deployment and recovery preparation checklist is in [`docs/operations/initial-deployment-runbook.md`](docs/operations/initial-deployment-runbook.md); it records pending gates and does not authorize production initialization.

## Responsibilities

- Canonical asset IDs and durable allocation counters.
- Project registration and authoritative asset-record persistence.
- Authenticated GitHub Contents HTTP transport and GitHub-backed binary objects with size/SHA-256 verification.
- Quota measurement, reservations, and admission checks.
- Dependency-aware lifecycle rules, creator approval, and typed remote-absence evidence.
- Trusted-host actor context and checkpointed lifecycle orchestration across binary objects, registry records, and audit events; automatic recovery is limited to explicitly covered failure paths.
- Revisioned operation envelopes, immutable audit events, and reconciliation primitives.

## Repository boundary

- **StorageMason-TS:** reusable storage engine and host-facing contracts.
- **Project asset repository:** each registered project/user-specific repository holds that project's binaries, registry, metadata, and evidence. `ResourceMason-TS` is the current TaleSmith-owned instance, not a hard-coded engine dependency.
- **TaleSmith:** application workflows and user-facing behaviour. Its distribution installer is responsible for creating and registering an independent asset repository for each user/fork. Recipients should not need to fork or manually edit the original `ResourceMason-TS` repository; this installer integration remains pending.

The engine must not hardcode TaleSmith catalogues, a shared asset repository, or production asset data.

## Safety model

The package uses injected authenticated transports; it does not store or manage credentials. `GitHubContentsHTTPTransport` provides a standard-library HTTPS implementation with per-request token-provider injection, strict API-host validation, redirect rejection, and no automatic retries. See [`docs/architecture/github-contents-transport.md`](docs/architecture/github-contents-transport.md) for the runtime credential and recovery contract. Unit tests use deterministic in-memory or simulated providers. GitHub Contents compare-and-swap protects individual document writes but is not a distributed lock or a transaction across binary objects, registry records, quota ledgers, operation envelopes, and audit events.

Lifecycle orchestration is implemented as a recoverable sequence, not a distributed transaction. The process-local project mutation queue serializes operations only within one process; the initial deployment must enforce one authoritative writer per project. The exported `validate_single_writer_deployment(replicas=1, worker_processes=1, autoscaling_enabled=False)` helper provides a fail-fast check for this topology; the host must call it before constructing writable services and keep those settings enforced by its deployment platform. Threads within that one process remain supported. This helper validates declared configuration; it does not discover or control infrastructure on its own. Registry CAS conflicts and ambiguous provider outcomes are gated for reconciliation, and audit retries reuse a stable event ID. The HMAC assertion issuer/verifier and injected key/replay interfaces are implemented. `GitHubContentsHostAssertionReplayGuard` provides a durable create-once replay marker using a dedicated security-state repository. PR #115 added the typed host-session boundary and GitHub-backed security composition; PR #116 added the secret-manager/key-rotation deployment runbook; PR #117 bound the audit proof reference into the HMAC signature and added outage tests (509 tests passed in exact-head and post-merge CI). The host-session callback still must validate real identity-provider sessions/tokens, and production secret-manager/replay-repository provisioning remains external. See [`docs/security/host-assertion-operations.md`](docs/security/host-assertion-operations.md). Other production blockers include broader lifecycle recovery coverage, controlled live-provider validation, and an operational single-writer boundary. Upload, verified retrieval, and quota-reserved upload orchestration exist at the engine-contract level; TaleSmith host integration remains pending. Production use remains disabled until those gates are reviewed and validated.

No production registration, assets, or registry state are created by installing or testing this package.

## Development

Requires Python 3.11 or newer.

```bash
python -m pip install -e ".[test]"
pytest
```

CI runs the test suite on pushes and pull requests. Lifecycle and upload orchestration tests use in-memory/simulated stores; no production credentials or live asset operations are required.

## Roadmap and execution tracker

**Last audited:** 2026-12-31  
**Repository:** `TasavvurSmith/StorageMason-TS`  
**Default branch:** `main`  
**Baseline commit:** `3257bb01084b0a5544e54b995fae07858cf891335cef2df36ed5eac730c7d3b0`  

> Living tracker: update after each meaningful merged milestone. Mark an item complete only when the implementation/document is on main and its required validation has passed. Planned or unmerged work is not complete.

## 1. Objective and repository boundaries

Build `StorageMason-TS` as a reusable, project-agnostic asset storage engine. It owns shared code, contracts, validation and orchestration. Each project owns its own asset binaries, authoritative registry, metadata and project-specific state.

- Engine: `TasavvurSmith/StorageMason-TS`
- TaleSmith assets/registry: `TasavvurSmith/ResourceMason-TS`
- Application: TaleSmith
- Future projects must be supported without hardcoding TaleSmith-specific assumptions into the engine.

## Current progress snapshot

**Latest verified implementation status (2026-12-31):** PRs #95–#118 are merged. The storage engine now includes permanent-deletion policy enforcement (no new Trash writes), verified ZIP export and archive-before-delete orchestration, durable quota admission and exact archive reservations, complete measured inventory categories, trusted-host production pipeline admission, GitHub-backed storage/inventory factories, typed host-session composition, HMAC assertion signing and verification, durable replay protection, and security/deployment runbooks. PR #118 hardened empty session input and enforces the typed `HostSessionIdentity` boundary even when a custom validator is injected. The latest exact-head and post-merge `main` CI runs passed **515 tests**.

**Roadmap audit (2026-12-31):** 149 tracked checklist entries: 125 complete, 12 partially complete and 12 pending. Counting partial entries as half gives **87.9% weighted checklist progress**. This is a documentation/checklist measure, not a production-readiness score. The earlier 87.5% and 91.2% figures used incomplete counting methods and are superseded by this full status-aware recount.

**Project phase:** Core engine implementation is substantially complete. No additional standalone storage feature/module is currently approved or required. Remaining work is primarily integration and operational validation: connect TaleSmith to the engine and `ResourceMason-TS` contracts; validate real identity-provider sessions and provision/rotate secrets and replay-state storage; wire and validate the production adapters; enforce the single-writer deployment boundary; and perform controlled live-provider/repository checks after the security gates are satisfied. Distributed coordination and multi-host fencing remain a separately deferred requirement, to be implemented only if the deployment actually needs multiple writers. Production credentials, production initialization and live asset operations remain disabled.

- [x] One reusable engine repository; project-specific asset repositories remain separate.
- [x] Project registration is required before engine use; cross-project access denied by default.
- [x] Asset ID format: `PROJECT-STORY-PURPOSE-TYPE-DDMM.SERIAL`.
- [x] DDMM represents upload/registration date in the project's timezone, not original file creation date; full upload timestamp stored separately.
- [x] Serial scope: project + story/shared scope + purpose + file type + upload date. IDs are never reused.
- [x] TaleSmith quota: exactly 800,000,000 bytes; warnings at 700,000,000 and 750,000,000 bytes.
- [x] At hard quota, reject new story initiation/pipeline triggers with `can't initiate due to lack of storage`; do not abruptly stop running pipelines.
- [x] Exact duplicates use SHA-256; visual similarity is only a review hint. Never auto-delete or merge duplicates.
- [x] Lifecycle: no Trash, soft-delete or restore workflow. Cleanup is direct permanent deletion or verified ZIP export followed by permanent deletion; historical Trash records are cleanup-only.
- [x] Manual cleanup is default. Permanent deletion requires registered-creator approval and dependency checks.
- [x] Original and preview objects form one logical lifecycle unit.
- [x] Same operation ID + same canonical fingerprint resumes; different fingerprint is rejected.
- [x] Lifecycle orchestration is a recoverable sequence, not a distributed transaction.
- [x] Initial trusted-host deployment is single-writer per project. Process-local mutation queue is not a distributed lock.
- [x] No production credentials, production initialization or destructive live operations until security and recovery gates pass.

## 3. Current baseline — existing implementation

- [x] Upload pipeline generates a project-unique `stored_filename` by appending the canonical Asset ID; repeated source names/prompts remain distinguishable while `original_filename` preserves source provenance.

### Source modules present

- [x] Asset identity/allocation: `asset_id.py`, `allocator.py`, `counters.py`, `counter_persistence.py`.
- [x] Project registration/configuration: `project.py`.
- [x] Asset persistence/registry: `persistence.py`, `registry.py`.
- [x] Binary-store contract and GitHub-backed store: `binary_store.py`.
- [x] Quota/admission/reservations: `quota.py`, `quota_admission.py`, `quota_reservations.py`, `quota_persistence.py` (`MeasuredUsageSnapshot` accounts for active assets, historical Trash bytes, previews, metadata, ZIP archives and final-video bytes).
- [x] Trusted GitHub inventory measurement: `repository_inventory.py` reads one complete recursive Git tree, validates authoritative asset registry records and every referenced source/preview object, and measures active assets, historical Trash bytes, previews, metadata, archives and final MP4s. Truncated trees, missing objects, mismatched sizes and malformed records fail closed.
- [x] Production pipeline preflight/reservation gate: `production_admission.py` (requires verified inventory and a positive byte estimate for assets, previews, metadata and final video; durably reserves the full estimate before invoking the pipeline callback; uncertain runs remain counted for reconciliation).
- [x] Trusted-host production boundary: `trusted_host.py` (`TrustedHostProductionPipelineService` authenticates the host actor, resolves active project registration, binds the quota ledger to the registered repository/path/policy and revalidates immediately before the provider callback).
- [x] Upload orchestration: `upload_orchestration.py`, `upload_pipeline.py` (end-to-end Asset ID → combined quota reservation → verified original/preview → registry commit).
- [x] Lifecycle primitives/object executor: `lifecycle.py`, `lifecycle_objects.py`.
- [x] Verified ZIP archive builder/read-back verifier: `asset_archive.py` (creates the archive, verifies provider read-back, member inventory and hashes; deliberately does not delete sources).
- [x] Archive-before-delete orchestration: `archive_deletion.py` (re-reads the current record, reserves exact ZIP bytes in the durable quota ledger before a new provider write, commits only after read-back/CRC/inventory/member-hash verification, and delegates to creator-approved deletion only after quota settlement; uncertain writes remain counted for reconciliation).
- [x] Creator approval/dependency graph: `creator_approval.py`, `dependency_graph.py`.
- [x] Operation envelopes/evidence: `operation_envelope.py`, `lifecycle_evidence.py`.
- [x] Audit/reconciliation primitives: `audit.py`, `lifecycle_audit.py`, `reconciliation.py`.
- [x] Process-local mutation queue: `mutation_queue.py`.
- [x] Focused tests exist for the above primitive modules (22 test files observed at baseline; trusted-host authentication and lifecycle coordinator tests now merged).

### Repository and CI

- [x] README and architecture documentation exist.
- [x] GitHub Actions test workflow exists.
- [x] PR #8 lifecycle reason/fingerprint conformance merged.
- [x] PR #9 trusted-host lifecycle orchestration design merged.
- [x] PR #10 trusted-host actor authentication, PR #11 lifecycle coordinator, PR #12 restore/permanent-delete tests, PR #13 registry/audit recovery hardening, PR #14 dependency/approval preflight, PR #15 original-object timeout recovery, PR #16 same-operation replay, PR #17 ambiguous registry-write recovery, PR #18 documentation refresh, PR #19 distinct-operation contention/approval replay tests, PR #20 source-delete recovery/partial-preview tests, PR #21 verified asset retrieval, and PR #22 end-to-end quota-reserved upload pipeline, PR #23 upload failure-injection tests, PR #24 trusted-host project registration resolver, and PR #25 authenticated trusted-host upload entrypoint merged to `main`.
- [x] PR #11 exact-head test workflow [run #52572175401](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52572175401) passed.
- [x] PR #12 exact-head full test workflow [run #52572458031](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52572458031) passed; PR #12 squash-merged as `39124ada792780ec16a023c8e9a9a71cd9893f5cfb5c7b64dbb10d0cc1a9b578`.
- [x] PR #13 exact-head full test workflow [run #52572774777](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52572774777) passed; PR #13 squash-merged as `a535cbdca2433d9e81878c541fa2914661db29db11ba1ef1299b3ec93dfb7186`.
- [x] PR #14 exact-head full test workflow [run #52573011375](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52573011375) passed; PR #14 squash-merged as `466b8aa5b427a59f6e899aec57bcb8ec9fc1e86ce3bb174cf1e83618237665cb`.
- [x] PR #15 exact-head full test workflow [run #52573209683](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52573209683) passed; PR #15 squash-merged as `ce264a85e92c7c6f65b5e38f2714a5c624df9293a3cfb6f81dd1ae4025974163`.
- [x] PR #16 exact-head full test workflow [run #52573421190](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52573421190) passed; PR #16 squash-merged as `d88dc114366375b61183574366f3d8249754c3c8449a39273eced8eee3146544`.
- [x] Post-merge `main` CI [run #52573516506](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52573516506) passed on the PR #16 merge commit.
- [x] Post-merge `main` CI [run #52573292879](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52573292879) passed on the PR #15 merge commit.
- [x] Post-merge `main` CI [run #52574303314](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52574303314) passed on PR #17 merge commit `4fbad9d1`; 300 tests passed.
- [x] PR #19 exact-head full test workflow [run #52574808673](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52574808673) passed (302 tests); PR #19 squash-merged as `854f407e7a78122805ce2a9bc847dc5b5983098990ee5439bdcd19de8f98fb`.
- [x] Post-merge `main` CI [run #52574884067](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52574884067) passed on PR #19 merge commit (302 tests).
- [x] PR #20 exact-head full test workflow [run #52575165315](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52575165315) passed; PR #20 squash-merged as `9b9300bea15c5ee59a803083c8733ca9783d14056af6d48124fa6c1cbba2b457`.
- [x] Post-merge `main` CI [run #52575255348](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52575255348) passed on PR #20 merge commit (304 tests).
- [x] PR #21 exact-head full test workflow [run #52575740993](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52575740993) passed (313 tests); PR #21 squash-merged as `22cd935d11b35b89a0371b2efd8ee0487109eeab9f29470e6a4210cc51b85785`.
- [x] Post-merge `main` CI [run #52575836525](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52575836525) passed on PR #21 merge commit (313 tests).
- [x] PR #22 exact-head full test workflow [run #52578585623](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52578585623) passed (326 tests); PR #22 squash-merged as `48c35afa677ed9316b27b6a71bcdcd5593b1070d210c7c379d0caf3d0ccf95e1`.
- [x] Post-merge `main` CI [run #52578692874](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52578692874) passed on PR #22 merge commit (326 tests).
- [x] PR #23 exact-head full test workflow [run #52579041040](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52579041040) passed (329 tests); PR #23 squash-merged as `a22b6ab150f22d95c8ac8f10dfc60300de89ed747ff1c4ef0acf0ed8302bdf48`.
- [x] Post-merge `main` CI [run #52579186897](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52579186897) passed on PR #23 merge commit (329 tests). PR #18 was documentation-only and its diff was reviewed before merge.
- [x] PR #24 exact-head full test workflow [run #52581652634](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52581652634) passed (342 tests); PR #24 squash-merged as `b4096d5f1ed47311ec7b785949d2b6946d93b078bce40cbeac9428cb0f807579`.
- [x] Post-merge `main` CI [run #52581760206](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52581760206) passed on PR #24 merge commit (342 tests).
- [x] PR #25 exact-head full test workflow [run #52582398555](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52582398555) passed (349 tests); PR #25 squash-merged as `2acd29dc6cb9e0be5a011673b1f166879b6e82d02e1346514d7a29194671c855`.
- [x] Post-merge `main` CI [run #52582504680](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52582504680) passed on PR #25 merge commit (349 tests).
- [x] PR #26 exact-head full CI [run #52582796697](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52582796697) passed (352 tests); PR #26 squash-merged as `aba4171e7a258af0607cf40e614b7ee54cc3c2eaed4ef09ae0690a4e220bd905`.
- [x] Post-merge `main` CI [run #52583170575](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52583170575) passed on PR #26 merge commit (352 tests).
- [x] PR #27 exact-head full CI [run #52583453448](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52583453448) passed (357 tests); PR #27 squash-merged as `551119b7f6094d85f2f906d68f19b31e5cde3021de56ec23598b1187ac6814db`.
- [x] Post-merge `main` CI [run #52583611452](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52583611452) passed on PR #27 merge commit (357 tests).
- [x] PR #28 exact-head full CI [run #52585827500](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52585827500) passed (361 tests); PR #28 squash-merged as `07eb23fed9a36fa73e6ab958d8c09382171bc0b1281d05be1bcdb6b9b60f16ed`.
- [x] Post-merge `main` CI [run #52585924123](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52585924123) passed on PR #28 merge commit (361 tests).
- [x] PR #29 exact-head full CI [run #52586528144](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52586528144) passed (378 tests); PR #29 squash-merged as `3a588d725f9a1a8400232fd4ab9d2b36fc229b6842f99dbad7857dff14320950`.
- [x] Post-merge `main` CI [run #52586643233](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52586643233) passed on PR #29 merge commit (378 tests).
- [x] PR #30 exact-head full CI [run #52586910622](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52586910622) passed (379 tests); PR #30 squash-merged as `ff899df554e6900f2d97f8815d76f20d15f77abd9d3d188d7acce4bbe73f8f9f`.
- [x] Post-merge `main` CI [run #52587041033](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52587041033) passed on PR #30 merge commit (379 tests).
- [x] PR #31 exact-head full CI [run #52587527940](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52587527940) passed (382 tests); PR #31 squash-merged as `af569aae6cea5054020f1ce0cb8d869418d3d491c89d4f3a9a91a30f86c5ea13`.
- [x] Post-merge `main` CI [run #52587638151](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52587638151) passed on PR #31 merge commit (382 tests).
- [x] PR #32 documentation diff reviewed and merged as `917181ad4b5251102205e34c018252e2aa6e8f9e2d2e658a358c5968df3d2fc8`; exact-head CI [run #52587910501](https://github.com/TasavvurSmith/StorageMason-TS/actions/runs/52587910501) passed (382 tests).

## 4. Implementation roadmap and outstanding work

### Lifecycle coordinator and trusted host
- [x] Inspect/freeze current interfaces: lifecycle, object executor, envelope store, evidence, registry, audit and mutation queue.
- [x] Typed trusted-host actor assertion, proof-verifier contract and expiring project-scoped authenticated context implemented; fail-closed tests passed in merged PR #10.
- [x] `LifecycleOperationCoordinator` merged in PR #11: authenticated actor binding, full process-local project mutation lease, durable envelope checkpoints, binary move/delete verification, registry CAS and stable audit event ID. This is a coordinator baseline, not a claim that every recovery path is complete.
- [x] Coordinator persists `prepared` before provider calls and holds the project mutation lease across the workflow without nesting the existing non-reentrant lifecycle coordinator queue; PR #11 CI passed.
- [x] Coordinator implements the ordered checkpoints `prepared → remote_started → remote_verified → registry_committed → audit_committed`; ambiguous binary outcomes are flagged for reconciliation. Broader recovery and failure-injection coverage remains open.
- [x] With trusted project registration, lifecycle record/envelope/audit stores and asset source/destination paths are restricted to registered required-path roots; invalid paths fail before envelope creation or provider side effects (PR #80).
- [x] Same operation ID is bound to request fingerprint, actor, revision, transition, reason and approval payload; mismatches rejected. Same completed request replay is covered by passing tests.
- [x] Original and preview are executed independently using frozen paths; executor verifies destination size/SHA-256 and exact source absence.
- [x] Per-object evidence is persisted when a binary phase fails; registry remains unchanged and operation is marked reconciliation-required. PR #15 adds a provider-timeout-after-acceptance case proving uncertain destination creation is not blindly retried.
- [x] Registry transition occurs only after remote verification; permanent deletion code requires verified absence proofs for every stored object. PR #12 tests the complete creator-approved permanent-delete path, and PR #14 verifies blocking dependencies are checked before any remote deletion.
- [x] Stable deterministic audit event ID and append-only idempotent audit store are wired after registry commit. PR #13 verifies an append that succeeds but loses its acknowledgement can be retried with the same event ID, without repeating binary operations.

### End-to-end and adversarial tests
- [x] Initial in-memory binary, registry, envelope and audit fakes added with coordinator success, replay and partial-binary uncertainty tests; more adversarial cases remain.
- [x] Successful move-to-trash, Trash → Active restore, and creator-approved Trash → Permanently Deleted end-to-end paths tested in PR #12.
- [x] Same-request replay and reason/revision conflict tests added; approval-payload conflict coverage remains.
- [x] Focused missing/invalid/expired/cross-project actor-authentication tests and coordinator project-scope/expiry checks added; PR #14 also tests rejected creator approval and dependency-blocked permanent deletion before provider side effects.
- [x] Preview-side create failure, original-object create timeout after destination acceptance, lifecycle destination-create acknowledgement loss resolved by exact destination read-back, original-source delete timeout resolved by exact absence proof, preview-source delete failure after the original move, and permanent-delete acknowledgement loss before/after provider commit are tested. Unresolved partial outcomes block automatic replay and keep the registry unchanged.
- [x] Test registry CAS conflict, remote-write acknowledgement loss, read-back outage and audit append uncertainty: exact registry read-back confirms a committed write; inconclusive write/read-back persists `reconciliation_required`; audit uncertainty remains at `registry_committed` and retries only the stable idempotent audit append.
- [x] Test lifecycle checkpoint write acknowledgement loss combined with read-back outage at `remote_started`, `remote_verified`, `registry_committed` and `audit_committed`, plus `PREPARED` envelope-create acknowledgement loss/conflict with exact read-back and read-back outage: classify uncertainty as reconciliation-required; retry resumes from the persisted phase without repeating binary moves/deletes and preserves one audit event.
- [x] Test concurrent same-operation replay under the process-local single-writer boundary: two simultaneous callers serialize, reuse one completed envelope, and produce one binary lifecycle and one audit event.
- [x] Test concurrent distinct operation IDs targeting the same asset revision: exactly one wins; the other fails the revision check before any additional provider side effects. Multi-host locking remains out of scope.
- [x] Test permanent-delete replay with a changed creator-approval payload: the fingerprint mismatch is rejected without repeating deletion or audit.
- [x] Prove registry-CAS, ambiguous registry-write/read-back and audit-append uncertainty are never reported as success and do not repeat binary side effects. Original-object provider timeout, same-operation replay, and distinct-operation same-revision contention are covered; remaining provider failure-injection cases are tracked separately.

### Host and TaleSmith integration readiness
- [x] Define trusted-host entrypoint boundaries for authenticated upload and lifecycle operations; factories receive freshly resolved, project-bound registration context and must not write during construction (PRs #25–#26).
- [x] Pin the authoritative registration-store repository and path independently in trusted-host configuration; reject stores whose owner/repository/branch/path differ from the allowlist (PR #27).
- [~] Upload/lifecycle coordinators validate active project status, actor scope/expiry, coordinator registration and configured store bindings. Upload setup verifies exact repository/path binding for binary, registry, quota-ledger and Asset ID counter stores (PRs #77–#79); lifecycle stores and object paths are also restricted to registered roots (PR #80). A concrete HMAC-SHA256 host-assertion verifier validates signed claims, issuer/audience, key ID, bounded lifetime and one-time assertion IDs; deployment-owned key/replay adapters and credential rotation remain open.
- [x] Validate upload → binary verification → registry commit → combined quota accounting in-memory. PR #22 verifies original+preview quota is reserved once, binaries are SHA-256/size checked, registry is created only after verification, and ambiguous/partial outcomes retain quota for reconciliation. PR #23 injects mismatched existing binary paths and quota settlement failures before/after durable commit.
- [x] Add registry-bound verified retrieval for original and optional preview bytes; validate project/asset identity and registry size/SHA-256. Trash retrieval requires explicit opt-in; permanently deleted assets are denied. PR #21 tests missing records/objects, cross-project records, invalid IDs, status gates and tampered bytes.
- [x] Require every asset-record store adapter to expose its exact repository-relative path and enforce registered required-path roots before any binary write; missing or out-of-root registry paths fail closed and release the preflight quota reservation (PR #77).
- [x] Expose quota-ledger repository coordinates and require the upload coordinator's quota store to match the registered owner/repository/branch and a registered required-path root; pathless or misbound ledgers are rejected during construction (PR #78).
- [x] Require the Asset ID counter store's exact owner/repository/branch/project binding and canonical `registry/state/counters` path root to match the registered project; missing metadata or an unregistered root fails before upload work (PR #79).
- [ ] Connect TaleSmith to engine and ResourceMason-TS contracts using test/sandbox configuration.
- [ ] Confirm quota, asset-ID, preview, dependency and lifecycle contract compatibility.
- [x] Keep production asset initialization and destructive live operations disabled; no production credentials, initialization or destructive live operations were used during this development pass.

### Regression, audit and release gate
- [x] Run complete test suite and CI on the latest runtime code candidate: PR #85 exact-head CI run #52906466520 and post-merge `main` CI run #52906525339 both passed (464 tests).
- [~] Review type/API contracts, error paths, logs and secret handling. Static scan covered all 37 source modules: no hardcoded TaleSmith/ResourceMason-TS references, direct environment credential reads, inline credentials, debug prints, `eval`/`exec` or subprocess use were found. Core authentication, GitHub transport, project-boundary, lifecycle and upload contracts were inspected; PR #65 fixed a public export collision between lifecycle and retrieval missing-record errors, and PR #69 added a regression test for the authenticated transport's redirect-rejection handler. PR #73 also verifies the 100,000,000-byte per-object limit is enforced before network I/O. PR #82 adds a composed sandbox integration test using the real HTTP transport and registration, quota, counter, binary and registry adapters through the authenticated upload entrypoint. PR #83 adds the authenticated Trash lifecycle path, and PR #84 extends it through a complete restore cycle. Controlled live-provider and deployment-specific integration review remain pending.
- [x] Verify acknowledgement-loss/read-back recovery at every persisted lifecycle phase: `PREPARED`, `REMOTE_STARTED`, `REMOTE_VERIFIED`, `REGISTRY_COMMITTED`, and `AUDIT_COMMITTED`; reconciliation-required states remain deliberately blocked.
- [~] Quota admission carries forward committed uploads newer than the supplied inventory snapshot, preventing stale inventory scans from freeing already-consumed quota. PR #59 tests concurrent same-operation upload contention; PR #60 adds a four-way concurrent distinct-operation upload stress case covering unique Asset IDs, binary writes, per-asset registry records and committed quota reservations; PR #61 adds a ten-worker quota-admission boundary stress case (exactly eight 100 MB reservations admitted at the 800 MB limit); PR #62 exhaustively tests all 27 remote/registry/audit evidence combinations; PR #74 adds a 100-worker concurrent admission stress test (80 accepted, 20 rejected, exactly 800 MB reserved). PR #66 adds fail-closed tests for lifecycle create/delete acknowledgement loss followed by unavailable provider read-back; PR #67 adds matching original/preview upload read-back outage tests and verifies quota reservation plus retry blocking; PR #70 covers a committed registry write with unavailable read-back; PR #71 covers quota-ledger read-back outage after commit; PR #72 covers audit append/read-back outage with stable event replay; PR #73 tests rejection above the 100,000,000-byte Contents API object cap before network I/O. PR #81 adds a provider-evidence mismatch regression: a successful create response with incorrect SHA-256 evidence prevents registry commit and leaves quota reserved for reconciliation. Broader failure-injection and sustained-load coverage remain open.
- [x] Verified project isolation across project registration, trusted-host resolution, upload/lifecycle adapter bindings, quota/counter scope and registry-bound retrieval. Retrieval now checks project code and configured path roots before binary reads; PRs #44–#45 removed the last two project-specific validation messages, and a fresh scan of all 37 source modules confirms no TaleSmith/ResourceMason-TS literals remain in engine source.
- [x] Reconciled README, package map, upload/transport architecture notes and this checklist with the merged implementation; capability wording and release limitations match code/test evidence.
- [x] Declare functional completion only when all required functional gates are green. Functional completion has not been declared; TaleSmith integration and production gates remain open.
- [x] Record production blockers separately; do not waive safety gates. Outstanding deployment, identity, credential, live-provider and TaleSmith integration gates are itemized below.

## 5. Missing implementation / explicit gates

Not confirmed as implemented end-to-end on current main:

- [x] Actor assertion verification and project/expiry binding implemented and merged; concrete trusted-host proof adapter and deployment integration remain outstanding.
- [x] Baseline lifecycle coordinator joins envelope, object executor, registry CAS and audit append; complete recovery orchestration and all failure-path tests remain open.
- [~] Registry CAS conflicts are explicitly flagged for reconciliation; audit uncertainty safely retries only the stable idempotent append. PR #66 tests lifecycle mutation acknowledgement loss followed by unavailable destination/absence read-back; PR #67 tests original and preview upload acknowledgement/read-back outages; PR #70 tests registry acknowledgement loss with unavailable read-back; PR #71 tests quota settlement read-back loss; PR #72 tests audit append read-back loss and stable-event retry. Ambiguous provider and registry remote-write outcomes still need broader recovery coverage.
- [~] The upload coordinator now holds the configured reusable project mutation guard across quota admission, Asset ID allocation, binary writes/verification, registry commit and quota settlement (PR #59). The guard is backed by the process-local FIFO queue; trusted-host deployment wiring and multi-host coordination remain separate operational gates.
- [~] End-to-end in-memory tests cover trash, restore, permanent deletion, replay, selected partial-failure paths, and upload→registry→quota. Upload operations with unresolved reservations are intentionally blocked pending manual reconciliation.
- [x] Trusted-host project registration resolver reads the authoritative registration per protected operation, pins project/repository/branch against independent deployment configuration, rejects inactive/mismatched projects, and provides context freshness checks (PR #24).
- [x] Trusted-host upload and lifecycle entrypoints require authenticated actors, revalidate project scope/expiry around factory construction, and bind coordinators to the exact resolved registration (PRs #25–#26).
- [x] When a lifecycle coordinator is constructed with trusted project registration, record, envelope, binary and audit adapters must all match its exact repository owner/name/branch; cross-project adapters fail before operations (PR #28).
- [x] Registration-store owner/repository/branch/path are now independently pinned and validated; untrusted registration storage locations fail closed (PR #27).
- [~] Trusted-host adapter boundary, HMAC-SHA256 proof verifier and reusable GitHub Contents HTTP transport are implemented. A callback-backed runtime key resolver now delegates each lookup to a deployment-owned secret store without caching; concrete secret-manager client, identity-provider token/session validation, deployment-specific factory wiring and operational rotation/revocation procedures remain open. A generic composition factory now constructs a matched HMAC issuer/authenticator pair from injected key and replay adapters. A trusted-host HMAC assertion issuer now signs short-lived project-bound assertions for an already-authenticated CreatorIdentity. A create-only GitHub Contents replay-guard adapter is now implemented; repository/branch pinning and retention policy remain deployment concerns.
- [ ] TaleSmith integration tests against ResourceMason-TS contracts.
- [ ] Controlled live-repository validation of upload, read-back, conditional mutation and absence proof, only after host/security boundary is ready.
- [~] Initial deployment/recovery runbook is documented in `docs/operations/initial-deployment-runbook.md`; production initialization itself remains disabled pending identity, credential, live-provider and explicit authorization gates.
- [x] Multi-host coordination is explicitly deferred for the initial single-writer release; revisit only if deployment requires multiple writers.

## 6. Audit corrections / documentation follow-ups

- [x] Corrected the repository-owner example in `docs/architecture/architecture-baseline.md`; it now identifies `TasavvurSmith/StorageMason-TS` and labels the document as a historical architecture baseline.
- [x] Updated the architecture-baseline header to state its historical status, original date and pointer to the README roadmap; it no longer implies the main branch is still on the original draft branch.
- [x] Verified README, mutation queue implementation and architecture documentation consistently state that process-local serialization is not distributed locking; initial deployment requires one authoritative writer per project.
- [x] Audited README capability claims against implementation modules and focused tests on `main`; qualified lifecycle recovery wording to distinguish the durable checkpoint baseline and tested failure paths from full recovery/production readiness.
- [x] Added `docs/architecture/package-map.md` and linked it from README to document the current package modules and responsibility boundaries.

## 7. Completion definitions

### Functional end-to-end completion
- [~] Engine-level upload and retrieval paths are implemented and integrity-verified. Upload failure recovery is conservative/manual; TaleSmith host integration remains open.
- [x] Registry, quota and Asset ID allocation are joined in the engine upload coordinator with create-only binary writes, exact read-back, project-bound paths and conservative reconciliation.
- [~] Lifecycle coordinator executes the full checkpoint sequence and recovers acknowledgement-loss/read-back uncertainty at every persisted phase. Ambiguous binary provider outcomes and broader operational recovery remain conservative/manual.
- [~] Trusted-host engine services enforce signed actor proof, project scope/expiry, creator approval for permanent deletion, and dependency blocking. Deployment identity/session validation, production authorization-policy wiring, and deployment-owned key/replay persistence remain open.
- [x] Audit events are immutable frozen records; the create-only store verifies identical event content on replay, rejects event-ID collisions, and reconciles ambiguous commits. Unit and lifecycle-coordinator tests cover idempotent append and stable-event retry.
- [x] Automated in-memory end-to-end and failure-injection suite passes (450 tests, including upload, registry, quota-ledger, lifecycle, audit read-back outages, reconciliation, redirect rejection, per-object size-boundary and 100-worker quota stress cases). Controlled live-provider validation remains a separate gated task.
- [ ] TaleSmith uses the engine with ResourceMason-TS without project-boundary violations.

### Production-hardened completion — separate gate
- [ ] Secure credential provisioning/rotation and least-privilege permissions verified.
- [ ] Actual provider behaviour and conditional operations validated in controlled environment.
- [ ] Single-writer deployment and lease lifecycle operationally enforced.
- [~] Monitoring checks and conservative incident/recovery procedures are documented in `docs/operations/initial-deployment-runbook.md`. An independent backup destination plus export/restore procedure has not yet been implemented or tested; do not treat repository history alone as a verified backup.
- [ ] Production initialization explicitly reviewed and authorized.

### Multi-host completion — separate future scope
- [ ] Distributed coordination design selected.
- [ ] Lease expiry, split-brain, failover and fencing semantics implemented and tested.
- [ ] Multi-host failure-injection tests pass.

## 8. Change log
- **2026-12-30:** PR #76 merged after exact-head CI run #52677339264 passed (450 tests). Linked the initial deployment/recovery runbook from the README and made clear that it is preparation guidance, not production authorization. Squash merge: `8dd5fbd88f0ba822a2512c4cb64835a6bfff625af36857fd242ecd8ff2c91a84`.
- **2026-12-30:** PR #75 merged after exact-head CI run #52677169921 passed (450 tests). Added `docs/operations/initial-deployment-runbook.md` covering the single-writer deployment boundary, project/user-specific repository provisioning, identity/token/key prerequisites, sandbox validation, operational checks, conservative recovery and production gates. The runbook explicitly records that independent backup/export/restore is not implemented and that it does not authorize production initialization. Squash merge: `4e376de5e21bcc03beb8afcb0fb358ddd13bb14b3627021280a0a62f3ccd0d70`.
- **2026-12-30:** PR #74 merged after exact-head CI run #52676749949 passed (450 tests); post-merge `main` CI run #52676827664 also passed (450 tests). Added a 100-worker simultaneous quota-admission stress test: exactly 80 distinct 10 MB reservations are admitted, 20 rejected, and the ledger remains exactly at the 800 MB hard limit. This is in-process contention coverage, not a distributed-lock or sustained-duration load claim. Squash merge: `3919d0fce85f6cc1c8e9f0478d12fd6af03a125dbe7e32908810a05d4e9f92b8`.
- **2026-12-30:** PR #73 merged after exact-head CI run #52676434815 passed (448 tests); post-merge `main` CI run #52676545576 also passed (449 tests). Added a preflight regression test that rejects an object above the 100,000,000-byte GitHub Contents API cap before any network request. Corrected the architecture baseline to distinguish this 100 MB API limit from GitHub's separate 100 MiB regular-Git file cap. Squash merge: `c8355a1aeef4856ba711142f6e6d984e0a869ae60a19806b08d08e53a5ac184a`.
- **2026-12-30:** PR #72 merged after exact-head CI run #52676228645 passed (448 tests); post-merge `main` CI run #52676467132 also passed (448 tests). Added lifecycle audit failure injection for an append acknowledgement loss followed by unavailable read-back. A retry uses the same immutable event ID and does not repeat binary operations or create a duplicate audit event. Squash merge: `4f54a99a66b92a0c1e84ab67271e19b226e9121e66ddac162f321630dd3d110c`.
- **2026-12-30:** PR #71 merged after exact-head CI run #52676030604 passed (447 tests); post-merge `main` CI run #52676121130 also passed (447 tests). Added a quota-ledger read-back outage case after binary and registry commit. The reservation remains outstanding and automatic replay is blocked until reconciliation. Squash merge: `5734e828479ec2c8a6477ed3bfea17a57a2430c6033ee4b681273b6540436258`.
- **2026-12-30:** PR #73 merged after exact-head CI run #52676434815 passed (448 tests); post-merge `main` CI run #52676545576 also passed (449 tests). Added a preflight regression test that rejects an object above the 100,000,000-byte GitHub Contents API cap before any network request. Corrected the architecture baseline to distinguish this 100 MB API limit from GitHub's separate 100 MiB regular-Git file cap. Squash merge: `c8355a1aeef4856ba711142f6e6d984e0a869ae60a19806b08d08e53a5ac184a`.
- **2026-12-30:** PR #72 merged after exact-head CI run #52676228645 passed (448 tests); post-merge `main` CI run #52676467132 also passed (448 tests). Added lifecycle audit failure injection for an append acknowledgement loss followed by unavailable read-back. A retry uses the same immutable event ID and does not repeat binary operations or create a duplicate audit event. Squash merge: `4f54a99a66b92a0c1e84ab67271e19b226e9121e66ddac162f321630dd3d110c`.
- **2026-12-30:** PR #70 merged after exact-head CI run #52675689494 passed (446 tests); post-merge `main` CI run #52675763510 also passed (446 tests). Added a registry failure-injection case where the write commits but the exact read-back is unavailable. The upload coordinator retains the full quota reservation in reconciliation-required state, leaves the committed registry/binaries untouched, and blocks automatic replay. The automated in-memory end-to-end/failure-injection suite gate is now marked complete; controlled live-provider validation remains separate. Squash merge: `543d8ec4bc377dae1e43841966feec20df147be5ca6be4d4f33e1c342efe398d`.
- **2026-12-30:** PR #69 merged after exact-head CI run #52675412182 passed (445 tests); post-merge `main` CI run #52675492167 also passed (445 tests). Added a regression test that confirms the default GitHub Contents transport installs the redirect-rejection handler and refuses a 302 redirect to an unrelated host. Squash merge: `992f831d9fb850b4ae992bb7e570616a0f837c22217389e9cdf4d54660bd3860`.
- **2026-12-30:** PR #68 merged after exact-head CI run #52675178671 passed (444 tests). Clarified that `ResourceMason-TS` is the current TaleSmith-owned asset repository, not an engine dependency; TaleSmith's installer must create and register each user's independent project asset repository, so recipients do not manually fork or edit the original. Also clarified which trusted-host interfaces exist and which deployment-specific identity/secret/replay integrations remain pending. Squash merge: `26236b564b051a1f57d307eeb9e8705a23e8738f656cf93db7f963018b581cf8`.
- **2026-12-30:** PR #67 merged after exact-head CI run #52674958141 passed (444 tests); post-merge `main` CI run #52675033506 also passed (444 tests). Added original and preview upload failure-injection cases where the provider commits an object but read-back is unavailable. The coordinator leaves the logical quota reservation in reconciliation-required state, does not commit a registry record, and blocks automatic replay. Squash merge: `11aa80f6f9c1077e9e90938985c614a3615778cf22521ca7eb2d3cacd6ee0800`.
- **2026-12-30:** PR #66 merged after exact-head CI run #52674714918 passed (442 tests); post-merge `main` CI run #52674783749 also passed (442 tests). Added two lifecycle failure-injection cases: destination create committed but read-back unavailable, and delete committed but exact-absence read-back unavailable. Both assert fail-closed behaviour rather than falsely reporting success. Squash merge: `c420b0523c0c44ec041525068a21c2f460840de284f26bec8e276b5eba0d2d22`.
- **2026-12-30:** PR #65 merged after exact-head CI run #52674427708 passed (440 tests); post-merge `main` CI run #52674486842 also passed (440 tests). Fixed a package-level API collision where the retrieval `AssetRecordNotFoundError` import overwrote the distinct lifecycle error. Preserved the retrieval name and exported the lifecycle type as `AssetLifecycleRecordNotFoundError`; regression test verifies both exports and their uniqueness. Squash merge: `f81baade98798cf2687f967f146248615ece45e57df5496ac052eba7aeb171aa`.
- **2026-12-30:** PR #64 merged after exact-head CI run #52673833596 passed (439 tests); post-merge `main` CI run #52673906511 also passed (439 tests). Removed the unintended `push` trigger from the archive-extraction workflow; it now runs only through explicit `workflow_dispatch`. This fixes the auxiliary workflow failure observed after PR #63, when a workflow-file update auto-started extraction without the optional archive ZIP. The normal pytest workflow remained green throughout. Squash merge: `d9e735390b979a92f4c2393badb64456ec42844dfd767c572bd300da2cec381e`.
- **2026-12-30:** PR #63 merged after exact-head CI run #52673592834 passed (439 tests). Hardened archive extraction by rejecting HTTP redirects before authenticated GitHub API requests can be forwarded, and expanded push CI path coverage to all workflow definitions. Its post-merge pytest run #52673705898 passed (439 tests); the separate archive job exposed the pre-existing unintended self-trigger, fixed immediately in PR #64. Squash merge: `9ca31eae4f8c039238530f43e96ddce682cda41021baaa35963ad47ae706f83c`.
- **2026-12-30:** PR #60 merged after exact-head CI run #52658025341 passed (437 tests). Added a four-way concurrent distinct-operation end-to-end upload regression using the real process-local project mutation queue. The test verifies unique Asset IDs, separate per-asset registry records, four verified binary objects, four committed quota reservations, zero outstanding reserved bytes and queue cleanup. Squash merge: `886af80a6a011c0396f747bca1e0aa73b0936c368dc8fb70dadb2923add32fa5`. Post-merge `main` CI run #52658098285 also passed (437 tests); exact-head CI was green. Test-only change; broader failure-injection and sustained-load coverage remain open. No credentials, production initialization or live provider writes; ResourceMason-TS and TaleSmith untouched.
- **2026-12-30:** PR #59 merged after exact-head CI run #52657798981 passed (436 tests). The upload coordinator now holds the configured project mutation guard continuously across quota admission, Asset ID allocation, original/preview binary writes and verification, registry creation, and quota settlement/reconciliation. Added a reusable thread-safe `ProjectMutationQueue.guard(project_id)` adapter and `QuotaAdmissionService.admit_under_guard` to avoid nested acquisition of the intentionally non-reentrant queue. Added concurrent queue-guard and same-operation end-to-end upload regression tests. Squash merge: `50b50e45737964911e07e93c4c99ab979ed8070e1082e48e294eae5101551d53`. Post-merge `main` CI run #52657882585 passed (436 tests). This remains process-local single-writer coordination, not a distributed lock; trusted-host deployment wiring and multi-operation stress coverage remain open. No credentials, production initialization or live provider writes; ResourceMason-TS and TaleSmith untouched.

- **2026-12-29:** PR #32 documentation update merged after review; exact-head CI run #52587910501 passed (382 tests). Added `docs/architecture/github-contents-transport.md` describing injected runtime token provisioning, least-privilege permission boundaries, URL/redirect restrictions, ambiguous-write recovery and the limits of mocked validation. Refreshed README production blockers to reflect implemented upload/retrieval/quota orchestration while keeping TaleSmith host integration and production use gated. Squash merge: `917181ad4b5251102205e34c018252e2aa6e8f9e2d2e658a358c5968df3d2fc8`.

- **2026-12-29:** PR #31 merged after exact-head full CI run #52587527940 passed (382 tests); post-merge `main` CI run #52587638151 also passed (382 tests). Added a stateful mocked GitHub Contents/Blobs API integration suite exercising the real registration store (create/read/CAS), binary store (upload/read/delete/exact absence), and audit store (idempotent append/replay) through `GitHubContentsHTTPTransport`. No live repository writes or credentials were used. Squash merge: `af569aae6cea5054020f1ce0cb8d869418d3d491c89d4f3a9a91a30f86c5ea13`.

- **2026-12-29:** PR #30 merged after exact-head full CI run #52586910622 passed (379 tests); post-merge `main` CI run #52587041033 also passed (379 tests). Removed the final known `ResourceMason-TS`-specific wording from the reusable creator-approval validation error; invalid IDs now report a generic canonical Asset ID requirement. Added a regression test ensuring project names do not leak into core validation messages. Squash merge: `ff899df554e6900f2d97f8815d76f20d15f77abd9d3d188d7acce4bbe73f8f9f`.

- **2026-12-29:** PR #29 merged after exact-head full CI run #52586528144 passed (378 tests); post-merge `main` CI run #52586643233 also passed (378 tests). Added `GitHubContentsHTTPTransport`, a standard-library HTTPS implementation of the shared Contents transport contract. It accepts an injected runtime token provider, requests a fresh token per call, restricts URLs to safe `api.github.com` repository endpoints, rejects redirects, maps HTTP errors with provider request IDs, and never retries ambiguous writes. No production credentials or live provider operations were added. Squash merge: `3a588d725f9a1a8400232fd4ab9d2b36fc229b6842f99dbad7857dff14320950`.

- **2026-12-29:** PR #28 merged after exact-head full CI run #52585827500 passed (361 tests); post-merge `main` CI run #52585924123 also passed (361 tests). LifecycleOperationCoordinator now validates that its record, operation-envelope, binary-object and audit adapters target the exact owner/repository/branch in the supplied trusted project registration. Misbound adapters fail during construction before provider side effects. Added one parameterized regression case for each adapter. Squash merge: `07eb23fed9a36fa73e6ab958d8c09382171bc0b1281d05be1bcdb6b9b60f16ed`.

- **2026-12-29:** PR #27 merged after exact-head full CI run #52583453448 passed (357 tests); post-merge `main` CI run #52583611452 also passed (357 tests). TrustedHostProjectResolver now validates that its authoritative registration reader is bound to independently configured owner/repository/branch/path coordinates, preventing an injected store from silently reading another repository or path. Registration paths reject null bytes. Squash merge: `551119b7f6094d85f2f906d68f19b31e5cde3021de56ec23598b1187ac6814db`.
- **2026-12-29:** PR #26 merged after exact-head full CI run #52582796697 passed (352 tests); post-merge `main` CI run #52583170575 also passed (352 tests). Added TrustedHostLifecycleService: requires AuthenticatedHostActor, resolves active project registration per operation, checks context freshness and actor scope/expiry before and after factory construction, enforces exact coordinator project/registration binding, and supplies trusted-host clock time. Role authorization and concrete identity-provider integration remain deployment responsibilities. Squash merge: `aba4171e7a258af0607cf40e614b7ee54cc3c2eaed4ef09ae0690a4e220bd905`.

- **2026-12-29:** PR #25 merged after exact-head full CI run #52582398555 passed (349 tests); post-merge `main` CI run #52582504680 also passed (349 tests). Added `TrustedHostAssetUploadService`: requires verified `AuthenticatedHostActor`, reloads active project registration for each upload, checks registration freshness and project scope/expiry before and after trusted adapter construction, and rejects coordinators not bound to the exact resolved registration. Trusted factory remains responsible for constructing read-only adapters and enforcing business roles; no identity provider or credentials were added. Squash merge: `2acd29dc6cb9e0be5a011673b1f166879b6e82d02e1346514d7a29194671c855`.
- **2026-12-29:** PR #24 merged after exact-head full CI run #52581652634 passed (342 tests); post-merge `main` CI run #52581760206 also passed (342 tests). Added `TrustedHostProjectResolver`, immutable `TrustedHostProjectContext`, per-operation registration reload, project/repository/branch allowlisting, inactive-project rejection, and bounded context freshness. Resolver is read-only and does not manage credentials or claim distributed locking. Squash merge: `b4096d5f1ed47311ec7b785949d2b6946d93b078bce40cbeac9428cb0f807579`.
- **2026-12-29:** PR #23 merged after exact-head full CI run #52579041040 passed (329 tests); post-merge `main` CI run #52579186897 also passed (329 tests). Added failure-injection tests proving mismatched pre-existing binary bytes are never accepted as recovery and quota settlement failures before commit versus acknowledgement loss after commit leave registry/binaries intact while exposing the correct durable reservation state. Squash merge: `a22b6ab150f22d95c8ac8f10dfc60300de89ed747ff1c4ef0acf0ed8302bdf48`.
- **2026-12-29:** PR #22 merged after exact-head full CI run #52578585623 passed (326 tests); post-merge `main` CI run #52578692874 also passed (326 tests). Added `AssetUploadCoordinator` joining durable Asset ID allocation, one combined original+preview quota reservation, verified binary writes, and authoritative registry creation. Added project/repository/branch/path binding checks and prevalidated the complete registry record before binary side effects. Ambiguous partial uploads retain quota and block automatic retry; no automatic cleanup is attempted. Quota admission now carries forward committed bytes newer than a supplied inventory snapshot to prevent stale-snapshot undercount. Squash merge: `48c35afa677ed9316b27b6a71bcdcd5593b1070d210c7c379d0caf3d0ccf95e1`.
- **2026-12-29:** PR #21 merged after exact-head full CI run #52575740993 passed (313 tests); post-merge `main` CI run #52575836525 also passed (313 tests). Added registry-bound, SHA-256 verified retrieval for original and optional preview bytes, with project isolation and status gates. Squash merge: `22cd935d11b35b89a0371b2efd8ee0487109eeab9f29470e6a4210cc51b85785`.
- **2026-12-29:** PR #20 merged after exact-head full CI run #52575165315 passed; post-merge `main` CI run #52575255348 also passed (304 tests). Added source-delete acknowledgement-loss recovery using exact absence proof and preview-source delete failure coverage preserving original/preview partial evidence. Squash merge: `9b9300bea15c5ee59a803083c8733ca9783d14056af6d48124fa6c1cbba2b457`.
- **2026-12-29:** PR #19 merged after exact-head full CI run #52574808673 passed (302 tests); post-merge `main` CI run #52574884067 also passed (302 tests). Added distinct-operation same-asset contention coverage (one revision winner, one pre-side-effect conflict) and approval-payload replay binding for permanent deletion. Squash merge: `854f407e7a78122805ce2a9bc847dc5b5983098990ee5439bdcd19de8f98fb`.
- **2026-12-29:** PR #18 merged as a documentation-only change. README now describes the current lifecycle coordinator and outstanding release gates; the architecture baseline is explicitly historical, the active repository owner is corrected, and the old repository-availability snapshot is superseded. No runtime behaviour changed. Squash merge: `fbf5265125fcc4e9e15588535b7d33b292697ba9d04aaeac226a31511a49b2fe`.
- **2026-12-29:** PR #17 merged after exact-head full CI run #52574226190 passed (300 tests) and post-merge `main` CI run #52574303314 passed. Registry write acknowledgement loss is resolved only by exact read-back; inconclusive read-back now persists `reconciliation_required`, preventing automatic replay. Squash merge: `4fbad9d150215bb4f6cffef07283f2263ea2588570c84c9d1b75d12ffb534bd1`.
- **2026-12-29:** PR #16 merged after exact-head full CI run #52573421190 passed. Added a two-thread same-operation replay test proving the process-local project mutation queue serializes concurrent callers and prevents duplicate binary or audit side effects. This validates only the documented single-process boundary. Squash merge: `d88dc114366375b61183574366f3d8249754c3c8449a39273eced8eee3146544`.
- **2026-12-29:** PR #15 merged after exact-head full CI run #52573209683 passed. Added an original-object provider-timeout-after-acceptance test: the ambiguous destination write leaves registry unchanged, preserves source/preview, records reconciliation-required and blocks automatic replay, so the uncertain provider write is not repeated. Squash merge: `ce264a85e92c7c6f65b5e38f2714a5c624df9293a3cfb6f81dd1ae4025974163`.
- **2026-12-29:** PR #14 merged after exact-head full CI run #52573011375 passed. Dependency graph validation now runs while the envelope is still `prepared`, before remote move/delete operations. Tests prove blocking dependencies prevent permanent deletion without removing original/preview objects, and rejected creator approval creates no lifecycle envelope or destructive side effect. Squash merge: `466b8aa5b427a59f6e899aec57bcb8ec9fc1e86ce3bb174cf1e83618237665cb`.
- **2026-12-29:** PR #13 merged after exact-head full CI run #52572774777 passed. Registry CAS conflicts now persist `reconciliation_required`, blocking automatic replay; audit append acknowledgement-loss retries only the same stable event ID from `registry_committed`, with no repeated binary operations. Squash merge: `a535cbdca2433d9e81878c541fa2914661db29db11ba1ef1299b3ec93dfb7186`.
- **2026-12-29:** PR #12 merged after exact-head full CI run #52572458031 passed. Added end-to-end in-memory tests for Trash → Active restore and creator-approved Trash → Permanently Deleted, verifying original and preview movement/absence and audit events. Squash merge: `39124ada792780ec16a023c8e9a9a71cd9893f5cfb5c7b64dbb10d0cc1a9b578`.
- **2026-12-29:** PR #10 merged trusted-host actor authentication and PR #11 merged the recoverable lifecycle coordinator baseline. PR #11 exact-head CI run #52572175401 passed. Added trusted-clock actor-expiry validation and a regression test before merge.
- **2026-12-29:** Initial audited plan created from current main, merged lifecycle fingerprint work, orchestration design, source/test inventory and observed CI state.


- **2026-12-30:** Added deterministic project-unique stored filenames to the upload pipeline. The requested stored-name stem and extension are preserved, with the canonical Asset ID appended to prevent collisions when prompts or filenames repeat. Original filename remains provenance metadata. Added helper and pipeline regression tests. PR #33 exact-head CI run #52636657060 passed (390 tests); PR #33 squash-merged as `2d1adff430d6a3a381361da2f81544c081b145c43c4847a087b40115f517acc6`.

- **2026-12-30:** PR #33 merged after exact-head full CI run #52636657060 passed (390 tests). Added `unique_stored_filename`, which appends the canonical project-scoped Asset ID to the requested stored filename while preserving its extension; the upload pipeline applies it to every new registry record. `original_filename` remains unchanged as provenance. Squash merge: `2d1adff430d6a3a381361da2f81544c081b145c43c4847a087b40115f517acc6`. Post-merge `main` CI run #52636749169 also passed on the PR #33 merge commit.


- **2026-12-30:** Started the trusted-host identity-proof milestone on `feat/hmac-host-assertion-verifier`. Added HMAC-SHA256 verification over canonical signed actor/project/time/issuer/audience/key-ID claims, constant-time signature comparison, configurable maximum assertion lifetime, injected key resolution, and mandatory atomic single-use replay guard contract. Added regression coverage and deployment-boundary documentation. Test doubles are test-only; no production key provider, durable replay adapter, or live operations are included. PR #34 exact-head CI run #52637391944 passed (397 tests); PR #34 squash-merged as `cedd5044acc5ad5c91d689c511f7b37e8e3a0a1378fabc3d0a7a5fdc10a1660a`. Post-merge `main` CI run #52637480446 passed.

- **2026-12-30:** PR #34 merged after exact-head full CI run #52637391944 passed (397 tests). Added a concrete HMAC-SHA256 host-assertion proof verifier with canonical signed claims, issuer/audience binding, key-ID resolution, bounded assertion lifetime, constant-time signature comparison, and mandatory atomic replay-guard contract. Exported verifier and added deployment-boundary documentation. Production key and durable replay adapters remain external deployment work. Squash merge: `cedd5044acc5ad5c91d689c511f7b37e8e3a0a1378fabc3d0a7a5fdc10a1660a`. Post-merge `main` CI run #52637480446 was queued when recorded.


- **2026-12-30:** Added `GitHubContentsHostAssertionReplayGuard` on `feat/github-assertion-replay-guard`. It hashes assertion IDs into deterministic paths and uses create-only GitHub Contents writes as an atomic single-use claim; duplicate claims and ambiguous/missing acknowledgements fail closed. Added mocked transport integration tests and documented repository pinning, contention, rate-limit and retention boundaries. PR #35 exact-head CI run #52637851753 passed (400 tests); PR #35 squash-merged as `491d23a239f93a044e28d1d68db68bb8cca401e9d1ebb18c99a0cefe14c60a96`. Post-merge `main` CI run #52637929011 was queued at the time of this update.

- **2026-12-30:** PR #35 merged after exact-head full CI run #52637851753 passed (400 tests). Added `GitHubContentsHostAssertionReplayGuard`, using deterministic SHA-256 paths and create-only Contents API writes to enforce durable one-time assertion claims. Duplicate conflicts and ambiguous/missing acknowledgements fail closed; no retries or inferred success. Added mocked HTTP integration coverage and documented repository pinning, retention and contention limits. Squash merge: `491d23a239f93a044e28d1d68db68bb8cca401e9d1ebb18c99a0cefe14c60a96`. Post-merge `main` CI run #52637929011 also passed (400 tests).


- **2026-12-30:** Added CallbackHostAssertionKeyResolver on feat/callback-host-assertion-key-resolver. It delegates every key-ID lookup to an injected secret-store callback, deliberately avoids caching, and fails closed for revoked/missing/short keys or secret-store outages. This enables runtime rotation and revocation without embedding secrets or selecting a provider SDK. Added tests and deployment guidance; no production credentials or live secret-manager connection. Pending exact-head CI.

- **2026-12-30:** PR #36 merged after exact-head CI run #52641238599 passed (403 tests); post-merge `main` CI run #52641309056 also passed (403 tests). Added `CallbackHostAssertionKeyResolver`, which performs uncached per-key-ID secret-store lookups and fails closed on revoked/missing/weak keys or secret-store outages. Rotation and revocation can take effect on the next verification. No provider SDK, credentials, or live secret reads. Squash merge: `4155a8a08d18d17ef0a0abae63904023fffd9dfbfada86907cb4f436c4eb578f`.


- **2026-12-30:** Added HMACHostActorAssertionIssuer on feat/hmac-host-assertion-issuer. The trusted host can now issue short-lived (maximum five-minute), project/audience/issuer-bound assertions for a CreatorIdentity already authenticated upstream. Signing keys are resolved through the uncached deployment key resolver; missing/revoked keys and invalid clock/identity input fail closed. Added verifier round-trip and rejection tests plus documentation clarifying that IdP token/session validation and role authorization remain outside the engine. Pending exact-head CI.

- **2026-12-30:** PR #37 merged after exact-head CI run #52641509978 passed (406 tests). Added `HMACHostActorAssertionIssuer`, which signs short-lived (maximum five-minute), project/issuer/audience-bound assertions for an identity already authenticated by the host. Signing keys come from the uncached secret-store resolver; invalid identities, revoked keys, and invalid trusted-clock values fail closed. Tests verify issuer-to-verifier round-trip. IdP token/session validation and role authorization remain host responsibilities. Squash merge: `e80902e61c7f9697dc0ee225c820240b9b2cf2c02758812a6d58280c9fa1e8f1`. Post-merge `main` CI run #52641576433 passed (406 tests).


- **2026-12-30:** PR #38 merged after exact-head CI run #52641790899 passed (408 tests). Added `TrustedHostActorSecurity` and `build_trusted_host_actor_security`, composing a matched HMAC assertion issuer/authenticator with consistent issuer, audience, key resolver and lifetime policy. The factory requires injected key and durable replay adapters, rejects incompatible lifetime settings, and has round-trip/single-use replay and configuration-mismatch tests. Identity-provider authentication, role authorization, secret provisioning and production wiring remain deployment responsibilities. Squash merge: `98243b0ee301f67f51ddb5af5748a57124e54a7e9e558ae0bafd67b543711de9`. The PR-head CI passed; a separate post-merge `main` run was not yet returned by GitHub when audited.

- **2026-12-30:** PR #39 merged after exact-head full CI run #52643111495 passed (411 tests). Added `CallbackGitHubTokenProvider` to adapt deployment-owned secret lookup to the GitHub Contents transport; tokens are resolved afresh per request without caching, and missing, malformed or unavailable credentials fail closed before network access. Added direct and transport-level regression tests and deployment-boundary documentation. No secret-manager SDK, token minting, credentials or live provider calls. Squash merge: `6b893c156d3db4e447d0a9746831fb2e26ab110833863ba7cdc0af2acdc1399e`. Post-merge `main` CI run #52646187244 also passed (411 tests).


- **2026-12-30:** PR #40 merged after exact-head full CI run #52646541092 passed (412 tests). Hardened lifecycle checkpoint recovery: when an ambiguous checkpoint write is followed by a failed exact read-back, the coordinator now raises `LifecycleOperationReconciliationRequiredError` rather than leaking an unclassified provider exception. Failure-injection coverage proves that a remotely persisted `remote_verified` checkpoint with lost acknowledgement/read-back outage resumes at registry commit on retry without repeating binary moves or deletes. Squash merge: `c83b507b879afbdcaa82dc2deba680c49e33d4fc6439d6d03aaae2f6bfa3c3ed`. Post-merge `main` CI run #52646621983 also passed (412 tests).


- **2026-12-30:** PR #41 merged after exact-head full CI run #52646865063 passed (414 tests). Expanded lifecycle checkpoint acknowledgement-loss/read-back-outage tests across `remote_verified`, `registry_committed` and `audit_committed`; each retry resumes from the persisted phase, preserves exactly one audit event, and never repeats binary moves/deletes. No runtime behaviour changed. Squash merge: `9ff2d7616e9bc1c89a12c15bdaa112e5a041ba07e246c4021f8fa4685d043559`. Post-merge `main` CI run #52646935253 also passed (414 tests).


- **2026-12-30:** Reconciled two stale documentation checklist items: the architecture baseline already had the correct active repository owner and a clearly historical status/header. Marked those verified items complete; no runtime code or production configuration changed. Pending documentation-only PR validation.


- **2026-12-30:** PR #42 merged (`f701ee55ea276612332f7c286b3b0f651b1ddef296a3ee06be71e897a0169058`) after exact-head CI passed: 414 tests passed. Added a current package map and reconciled the process-local serialization documentation/checklist. No runtime code, credentials, production initialization or live provider writes changed in this documentation round.


- **2026-12-30:** PR #43 merged after exact-head CI run #52649811581 passed. Added `docs/architecture/package-map.md`, linked it from README, and reconciled the process-local serialization and repository-layout checklist items. Squash merge: `9b6872c6c3bad4a329d87dfeffc6c12492bd329718916987afc174330b9a3ab7`. Post-merge `main` workflow/status had not yet appeared in GitHub at the time of this update; do not treat post-merge CI as verified. No runtime code, credentials, production initialization or live provider writes changed.


- **2026-12-30:** PR #44 merged after exact-head CI run #52652075382 passed (417 tests). Hardened verified retrieval by requiring the trusted project's ASCII project code and registered repository path roots; foreign project-code Asset IDs and original/preview paths outside the allowlist are rejected before binary reads. Added three negative tests with zero-read assertions. Squash merge: `b5db625b1bf2ef05d9bf0207c6f97a3dbb1d586b222945fa39c74066847fb311`. Post-merge `main` CI run #52652151497 also passed (417 tests). Project-isolation audit remains open pending review of all reusable modules and adapter boundaries.


- **2026-12-30:** Confirmed post-merge `main` CI for PR #44: run #52652151497 passed all 417 tests on merge commit `b5db625b1bf2ef05d9bf0207c6f97a3dbb1d586b222945fa39c74066847fb311`. This main commit includes the preceding PR #43 documentation merge as well; GitHub did not surface a separate push-triggered workflow for the PR #43 merge commit.


- **2026-12-30:** PR #45 merged after exact-head CI run #52652427930 passed (421 tests). Removed the final two `ResourceMason-TS`-specific validation messages from reusable `registry.py` and `lifecycle_evidence.py`, replacing them with generic canonical Asset ID wording. Added `BulkManifestBinding` validation tests and updated registry regression coverage. Squash merge: `41909c60f022a5164aba04d5692c138165d1abd7c0bd8226d0de81018c9e865e`. Post-merge `main` CI run #52652567703 also passed (421 tests). Project-isolation/source-hardcoding audit is now complete across all 37 source modules.


- **2026-12-30:** Reconciled README capability language with the verified implementation/test boundary. Lifecycle coordination is now described as durable checkpointing with selected tested recovery paths, not an unqualified promise of complete recovery. Audited the listed implemented capabilities against source modules and focused test suites on `main`; full lifecycle recovery, production wiring and integration gates remain explicitly open. Marked the capability-claim evidence checklist complete.


- **2026-12-30:** PR #46 merged after exact-head CI run #52652741748 passed (421 tests). Reconciled README implementation claims with verified code/test coverage and clarified that lifecycle coordination has durable checkpoints plus selected tested recovery paths; full recovery and production readiness remain open. Marked the capability-claim evidence audit complete. Squash merge: `f60387773f147d9f8a4379f7df015e3e05e2da070fd3c000978a71917f1f605e`. Post-merge `main` CI pending visibility.

- **2026-12-30:** PR #47 merged after exact-head CI run #52652942467 passed (422 tests). Added explicit retrieval regressions proving a foreign project-code Asset ID is rejected before record resolution and a registry path outside the configured project roots is rejected before binary reads. These are additional defense-in-depth tests; project-isolation audit was already marked complete after PRs #44–#45. Squash merge: `674edc8d9c6497668aac274a3916b9e2a4129d6f84c5c5a0b9313c4d375823f2`. Post-merge `main` CI run #52653008864 passed (422 tests). No runtime code, credentials, production initialization or live provider writes changed.


- **2026-12-30:** PR #48 merged after exact-head CI run #52653125672 passed (425 tests). Hardened ambiguous initial `PREPARED` envelope creation with exact read-back reconciliation and fail-closed classification when read-back is unavailable. Expanded checkpoint acknowledgement-loss recovery coverage to `REMOTE_STARTED`; together with existing tests, every persisted phase (`PREPARED`, `REMOTE_STARTED`, `REMOTE_VERIFIED`, `REGISTRY_COMMITTED`, `AUDIT_COMMITTED`) now has recovery coverage. Binary provider ambiguity and operational recovery remain open. Squash merge: `4505182606c51f80c9cc2f900e224e4e78808dafb73b50804bab5c8a75e273df`. Post-merge `main` CI run #52653207059 also passed (425 tests).


- **2026-12-30:** PR #50 merged after exact-head CI run #52653421551 passed (426 tests). Added a stateful mocked GitHub Contents API test where the lifecycle destination PUT commits but its acknowledgement is lost; the executor recovers only after exact destination read-back verifies the expected bytes, then removes the source and confirms one destination object remains. Test-only change. Squash merge: `59f34338506ef989d55edbb351ce46fd811b9ba1fbaf8a2cd4fcd8e078869cd2`. Post-merge `main` CI run #52653507164 also passed (426 tests).


- **2026-12-30:** PR #51 merged after exact-head CI run #52653672641 passed (427 tests). Hardened the `PREPARED` create-conflict branch: failed read-back is now classified as reconciliation-required, an unconfirmed conflict is not misreported as a definitive intent mismatch, and a confirmed foreign actor/fingerprint remains a conflict. Added a concurrent-create/read-back-outage test proving no binary or audit side effects occur before safe retry. Squash merge: `e5bdfcb939fb5fc7e1f5b5c633350d7727554ca8a7836ecc17d143b8d2793e57`. Post-merge `main` CI run #52653757923 also passed (427 tests).


- **2026-12-30:** PR #52 merged after exact-head CI run #52653916716 passed (429 tests). Added stateful mocked provider tests for permanent-delete acknowledgement loss both after commit (recovered only by authenticated exact-object absence proof) and before commit (object remains and the executor fails closed). Test-only change. Squash merge: `5327406ec174cc10202c99af8e11cec30857952bf099e966e3e383438472b62d`. Post-merge `main` CI run #52654002784 also passed (429 tests).


- **2026-12-30:** Reconciled remaining checklist drift: distinct-operation same-asset contention is already covered by PR #19, so it is no longer listed as outstanding. Verified immutable audit-event records, create-only append, same-content replay, event-ID collision rejection and ambiguous-commit read-back against `audit.py`, `lifecycle_audit.py`, `tests/test_audit.py` and lifecycle coordinator tests. Reconciled README/package-map/upload/transport docs and release caveats with merged code/tests. Marked audit immutability/replay and documentation reconciliation complete; checklist now 108 complete, 7 partial, 25 open (80%).


- **2026-12-30:** PR #54 merged after exact-head CI run #52655994345 passed (430 tests). Added an end-to-end regression for the preview source delete being accepted by the provider while its acknowledgement is lost; exact absence verification permits completion only after the preview object is confirmed absent. Both original and preview objects are moved, registry status is committed, and exactly one audit event is recorded. Squash merge: `7e8ea360101d8570371b7ca857fc2267353fbf8c35ffd8b88e12d00f7671f444`. Post-merge `main` CI was not yet surfaced by GitHub when recorded; exact-head CI is green. Test-only change; no runtime code, credentials, production initialization or live provider writes changed.


- **2026-12-30:** PR #54 merged after exact-head CI run #52655994345 passed (430 tests). Added an end-to-end regression for the preview source delete being accepted by the provider while its acknowledgement is lost; exact absence verification permits completion only after the preview object is confirmed absent. Both original and preview objects are moved, registry status is committed, and exactly one audit event is recorded. Squash merge: `7e8ea360101d8570371b7ca857fc2267353fbf8c35ffd8b88e12d00f7671f444`. Post-merge `main` CI was not surfaced by GitHub at the time of the next audit; exact-head CI is green. Test-only change.

- **2026-12-30:** PR #55 merged after exact-head CI run #52656199804 passed (431 tests). Added a provider-level lifecycle move regression for a destination PUT timeout before provider commit. Exact destination read-back confirms absence, the typed ambiguous provider error is propagated, and the source remains untouched; no false success or source deletion. Squash merge: `ba2fdac10c7fb38f21c646c7b6649ea6377d81a58d2123e5b73e14dd560e1b30`. Post-merge `main` CI had not yet been surfaced by GitHub when recorded. Test-only change; no runtime code, credentials, production initialization or live provider writes changed.


- **2026-12-30:** PR #56 merged after exact-head CI run #52656392582 passed (432 tests). Added an end-to-end upload regression for an ambiguous first/original-object create failure before provider commit. The coordinator confirms the exact path is absent but conservatively retains the reservation as `reconciliation_required`, creates no registry record or binary object, and blocks retry; the allocated Asset ID serial is not reused. This documents the current fail-closed/manual-reconciliation policy rather than attempting an unsafe automatic release. Squash merge: `23736410f954fbec5beb53e53056122d700e520026d16cb2afc7f52000ded672`. Post-merge `main` CI had not yet been surfaced by GitHub when recorded. Test-only change; no runtime code, credentials, production initialization or live provider writes changed.


- **2026-12-30:** PR #57 merged after exact-head CI run #52656561357 passed (433 tests). Added an end-to-end preview upload acknowledgement-loss case: the provider commits the preview object but the response is lost; exact size/SHA-256 read-back recovers the preview without a second create, and the original+preview registry and combined quota reservation settle consistently. Squash merge: `cac5fac57602016a941cd7346d89569f653336d6ea250f68cb523ac2855c698b`. Post-merge `main` CI had not yet been surfaced by GitHub when recorded. Test-only change; no runtime code, credentials, production initialization or live provider writes changed.


- **2026-12-30:** PR #58 merged after exact-head CI run #52656838113 passed (434 tests). Added a concurrent quota-admission test using the real per-project `ProjectMutationQueue`: two simultaneous reservations are serialized, both remain in the durable ledger, and the second reservation lands exactly on the hard quota boundary without over-admission. This expands concurrency coverage for quota admission; it does not claim multi-host locking or full concurrent end-to-end upload validation. Squash merge: `4036bd663414817ea0c0c8daeefa1cd893910956bad8a361465ec5b5fdbf4b5a`. Post-merge `main` CI had not yet been surfaced by GitHub when recorded. Test-only change; no runtime code, credentials, production initialization or live provider writes changed.


- **2026-12-31:** PR #77 merged after exact-head CI run #52900234941 passed (452 tests). The asset upload contract now requires a repository-relative registry path; the coordinator rejects pathless or out-of-root record stores before binary writes. Added two regression tests confirming zero binary side effects and safe quota release. Squash merge: `e122818ce4f57a479cebaae7fbcf912cc90e285353b435e474c290c07bbdf438`.


- **2026-12-31:** PR #78 merged after exact-head CI run #52900598248 passed (455 tests). The GitHub quota-ledger adapter now exposes its owner/repository/branch/path, and `AssetUploadCoordinator` requires the ledger to match the registered project repository and an allowed path root. Added regressions for a foreign repository, an out-of-root ledger path and a missing path. Squash merge: `3ba3e5cc043ea815d5ad5a16de91c3f8594f51a31050a94b86f3448a2a5f65a1`.


- **2026-12-31:** PR #79 merged after exact-head CI run #52900880774 passed (457 tests). Asset ID counter stores now expose the canonical `registry/state/counters` root; upload coordinator construction requires exact owner/repository/branch/project binding and verifies that root is inside the project's registered required paths. Added regressions for missing repository metadata and an unregistered counter root. Squash merge: `0fe6372065ba638427233ea966e92471330a134474cc8d8f69475c0a64d34c56`.


- **2026-12-31:** PR #80 merged after exact-head CI run #52901351366 passed (462 tests). Lifecycle record, operation-envelope and audit stores now require roots inside the project's registered paths. Current asset source paths, resolved destinations and replayed envelope paths are checked against the same allowlist before remote side effects. Added regressions for out-of-root stores, sources and destinations. Squash merge: `480536b925bfd268aaeef26b54b0a01f45fb5e444f10786e5cad2d6804118285`.

- **2026-12-31:** PR #81 merged after exact-head CI run #52902129492 passed (463 tests). Added an upload-pipeline failure-injection regression for a provider that accepts a binary create but returns incorrect SHA-256 evidence. The coordinator rejects the evidence, does not write the registry record, and keeps the full quota reservation in `RECONCILIATION_REQUIRED`; no automatic retry or destructive cleanup is attempted. Squash merge: `fe35d7ac45ee065185ea0360d8d1f6da0cfa2a201789cd9b46fe16d64e1a8ed2`.

- **2026-12-31:** PR #82 merged after exact-head CI run #52902407733 passed (464 tests). Added a composed sandbox integration test that drives `TrustedHostAssetUploadService` through the real GitHub Contents HTTP transport and real registration, quota, Asset ID counter, binary-object and asset-record adapters. The test verifies the original and preview bytes, registry record, committed quota reservation and six expected repository documents/objects against a stateful fake GitHub API. Exact-head CI run #52902407733 and post-merge `main` CI run #52902474287 both passed (464 tests). No live repository, production credentials or production assets were used. Squash merge: `e0f1915a60b8ff1de3cd0d835d9466fb6d5aeea2a9e5e82a3cf35ceb740c002e`.

- **2026-12-31:** PR #83 merged after exact-head CI run #52902848590 passed (464 tests); post-merge `main` CI run #52906078896 also passed (464 tests). Extended the composed sandbox test through the authenticated lifecycle entrypoint using the real GitHub Contents HTTP transport and binary, registry, operation-envelope and audit adapters. It moves an uploaded original+preview pair into Trash and verifies the updated registry, verified destination bytes, source absence and terminal `AUDIT_COMMITTED` envelope. This remains simulated-provider integration, not live GitHub or production validation. Squash merge: `ce1cf675254ae562f2fc1fecf9b509592d2c4f516f568d6bfac4a0c2654b0afa`.

- **2026-12-31:** PR #84 merged after exact-head CI run #52906206484 passed (464 tests). Extended the composed sandbox test through a second authenticated lifecycle operation that restores the original+preview pair from Trash to registered active roots. Verified both restored object bytes, absence of Trash sources, updated registry status/revision and an `AUDIT_COMMITTED` restore envelope. Exact-head CI passed (464 tests); post-merge `main` CI is pending verification. This remains simulated-provider integration, not live GitHub or production validation. Squash merge: `35cd71ad0edb30efbf9e866de6cb7e330b9e3aad313591533f64326c504eacfa`.

- **2026-12-31:** PR #85 merged after exact-head CI run #52906466520 passed (464 tests). Extended the composed sandbox sequence through a second Trash transition and creator-approved permanent deletion. The approval is bound to the registered creator, project, exact Asset ID, operation ID and transition; the verifier is a deterministic test adapter. Verified original and preview absence, permanently-deleted registry state and terminal `AUDIT_COMMITTED` envelope. No live provider, production credentials or creator assets were used. Post-merge `main` CI run #52906525339 also passed all 464 tests. Squash merge: `a62bef70f42a6923166563386460b9d862d6d429585c5128622584a2f6310585`.


- **2026-12-31:** PR #86 merged after exact-head CI run #52906943400 passed (473 tests); post-merge `main` CI run #52908611746 also passed (473 tests). Added replay-guard failure-boundary coverage for create-only hashed markers, duplicate 409/422 responses, ambiguous transport failures, missing acknowledgements, timezone-aware expiry and invalid assertion IDs. These are mocked transport tests, not live GitHub permissions or deployed replay-store validation. Squash merge: `31b935fbfae0b8c77d6a55e8df86587c73ee6a41c6ee6bd3363a6c2c7c849e10`.


- **2026-12-31:** PR #87 merged after exact-head CI run #52908764245 passed (474 tests); post-merge `main` CI run #52908812938 also passed (474 tests). Added a two-thread contention test proving exactly one successful create-only replay claim for a shared assertion ID. Updated the repository owner references to `TasavvurSmith`. Checklist progress remains 87.5% because the test strengthens validation of an existing partial item rather than completing a new roadmap item. Squash merge: `0e41c0375b47d187ebe0e61f9553308ffd263bd96bebaa4a01ad2c0ad1aee2d1`.


- **2026-12-31:** PR #88 merged after exact-head CI run #52909232454 passed (475 tests); post-merge `main` CI run #52909291159 also passed (475 tests). Added an end-to-end HMAC key rotation/revocation test using the callback-backed key resolver: old-key overlap, new-key issuance/verification, immediate old-key rejection after revocation, and refusal to sign with the revoked key. This is an injected in-memory secret lookup, not a live secret-manager integration. Checklist progress remains 87.5%; production secret-manager wiring, identity/session validation and credential operations remain open. Squash merge: `594ac3899579399a385d9a7cce62c542c124363bdbcf8d77a854848a2f49d8c6`.


---

# Approved storage policy: permanent deletion and pipeline admission

## Capacity and warnings

The per-project storage ceiling is **800 MB (800,000,000 bytes)**. The quota is hard, not advisory.

| Measured usage | Storage behaviour | Production admission |
|---|---|---|
| Below 700 MB | Normal | Allowed only after estimated-output check |
| At/above 700 MB | First warning | Continue only if reservation fits |
| At/above 750 MB | Second warning | Continue only if reservation fits |
| At 800 MB / quota exhausted | Reject new writes | Lock the production pipeline |

The 700 MB and 750 MB thresholds are warnings. At 800 MB, no further asset storage is allowed and the associated production pipeline must be locked before generation or rendering begins. The admission decision must account for expected asset, preview, metadata and final-MP4 sizes; being below the hard ceiling does not guarantee enough room for a new run.

`ProductionPipelineAdmissionService.execute` now requires a verified inventory snapshot and a positive estimate broken down across assets, previews, metadata and final video. It durably reserves the combined estimate through `QuotaAdmissionService` before invoking the pipeline callback. If the reservation cannot be confirmed, the callback is never invoked. Concurrent runs count one another's durable reservations. An uncertain pipeline outcome or output-size overrun remains reserved and requires reconciliation; the service does not auto-release capacity. `TrustedHostProductionPipelineService` now binds the gate to a freshly resolved active project registration, verifies that the durable quota ledger belongs to the registered repository and required path, checks the registered quota policy, and revalidates the actor/context immediately before invoking the provider callback. The deployment factory must still wire this entrypoint ahead of every actual generation/render provider request and return trustworthy verified stored-byte evidence before commitment. Inventory and pipeline execution adapters are injected at service construction; callers cannot substitute a snapshot or arbitrary callback on each request. An unresolved reservation—including one left by a failed callback, expired actor/context or ambiguous completion—continues consuming quota and blocks an automatic same-operation rerun. The trusted-host entrypoint rejects ledger adapters whose repository coordinates or registry path do not match the authoritative project registration.

## Permanent deletion only

The approved lifecycle has no Trash/recycle-bin/soft-delete state and no restore operation. Cleanup is limited to:

1. **Export ZIP, verify, then permanently delete.** The archive must include the selected assets and the required associated metadata/evidence. Verify archive readability, file inventory and integrity before any source deletion. If export or verification fails, do not delete the sources.
2. **Permanently delete directly.** Execute the authorized permanent deletion for the selected targets without an intermediate Trash stage.

Permanent deletion must retain the required tombstone/audit evidence and preserve Asset ID allocation high-water marks so identifiers are never reused. Dependency checks, registered-creator approval, exact target/operation binding, provider-authenticated absence evidence, idempotency and recovery handling remain mandatory.

## Pipeline-mediated authority

The application/ChatGPT orchestrator must not have direct repository deletion credentials or unrestricted storage write access. It sends a typed request to the trusted pipeline/storage boundary. The engine validates trusted-host identity and scope, registered project and creator authority, operation reason, exact Asset IDs, dependencies, current registry revision, quota/reservation state and replay protection before executing. Every outcome is durably audited.

Read/reuse and regeneration requests also pass through authorized storage interfaces. A rejected MP4 should be rerendered from the existing registered assets; unchanged assets must not be regenerated or duplicated.

## Responsibility boundary

- StorageMason-TS owns generic quota enforcement, capacity reservations, storage admission, trusted-host controls, verified ZIP export, permanent deletion and audit/reconciliation.
- Each project repository owns its project-specific assets, previews, final deliverables, registry and project policy.
- The application orchestrator decides when to request work, but cannot bypass the engine's admission or deletion checks.

## Migration and implementation truth

The legacy Trash status remains readable only as historical registry data eligible for creator-approved permanent cleanup; it cannot be retrieved or restored. The authenticated trusted-host entrypoint, lower-level lifecycle state machine and operation coordinator all reject new Active → Trash writes. `VerifiedAssetArchiveExporter` verifies the persisted ZIP by read-back, CRC, exact inventory and member hashes. `ArchiveBeforeDeleteService` now gates coordinator deletion on a verified archive for the exact current registry revision, and fails closed if export verification fails or the revision is stale. It shares the lifecycle binary backend and delegates actual deletion to the existing creator-approved lifecycle coordinator. The host-facing entrypoint accepts an optional archive path for this route. Remaining gates: deployment factory must wire this decorator for archive-enabled cleanup; the production generator/render adapters must be invoked only inside `TrustedHostProductionPipelineService` callbacks and provide the complete output estimate, inventory snapshot and completion evidence. Unit/simulated-provider coverage is not production authorization.


- **2026-12-31:** Runtime migration slice: disabled Trash → Active restore at both the lifecycle transition and composed coordinator boundary; removed the public `allow_trash` retrieval override so legacy Trash records cannot be read. Legacy Trash records remain eligible for creator-approved permanent deletion to support safe cleanup. Added unit and composed-operation regressions proving restore is rejected before provider/registry mutation and Trash retrieval performs no binary read. Active → Trash legacy writes, ZIP export-before-delete, quota hard-lock/admission and durable reservation work remain open.


- **2026-12-31:** Extended the composed trusted-host integration test to exercise direct Active → Permanently Deleted cleanup through the authenticated entrypoint and real GitHub Contents HTTP transport. Creator approval is bound to the registered creator, exact Asset ID and operation; both original and preview absence are verified before the registry tombstone and audit commit. The integration remains a simulated provider test, not live production authorization.


- **2026-12-31:** Closed the authenticated-entrypoint write gap for legacy Trash: `TrustedHostLifecycleService` now rejects Active → Trash before resolving the project or constructing a coordinator. Added a regression proving no registration read or coordinator invocation occurs. Lower-level coordinator legacy support remains and is not considered policy-compliant.


- **2026-12-31:** PR #95 closed the trusted-host Active → Trash write boundary; PR #97 removed the transition from the lower-level lifecycle state machine and operation coordinator. Both exact-head and post-merge `main` CI passed. PR #98 added verified ZIP creation/read-back verification; exact-head and post-merge `main` CI passed. Follow-up work adds retry-safe exact archive read-back after ambiguous create acknowledgements and `ArchiveBeforeDeleteService`, which verifies the exact current registry revision's archive before delegating to creator-approved permanent deletion. The archive path is constrained to registered project roots. Host factory wiring, durable archive evidence/recovery across process crashes, hard pipeline lock and quota-reservation admission remain open until separately validated.

- **2026-12-31:** Added `ProductionPipelineAdmissionService`: it requires a fresh verified inventory and a complete positive estimate across assets, previews, metadata and final video; persists the combined reservation before calling the pipeline; blocks unresolved operation replay; commits only after verified stored-byte completion evidence; and keeps failed/uncertain or over-budget runs counted for reconciliation. The production host must still wire this gate ahead of all generation/render provider calls and provide trustworthy inventory/size evidence.

- **2026-12-31:** Added `TrustedHostProductionPipelineService` as the authenticated entrypoint for the production quota gate. It rejects missing/untyped actors before project resolution, reloads the active project registration, obtains the inventory snapshot from an injected trusted loader (never from caller-supplied measurements), binds ledger repository/branch/path/project and quota policy to that registration, and invokes an application-owned pipeline runner only after durable reservation and a second actor/context check. Deployment-specific provider factory wiring and trustworthy inventory/size/completion adapters remain outstanding.

- **2026-12-31:** Hardened the trusted-host production entrypoint: inventory is now obtained from a trusted injected loader rather than accepted as caller input, and the pipeline runner is injected at service construction rather than supplied per request. The host binds ledger repository coordinates, path and quota policy to registration, then revalidates actor/context immediately before invoking the trusted runner. Tests cover missing inventory and actor expiry during reservation persistence. Actual provider adapters remain deployment-owned.

- **2026-12-31:** PR #103 merged after exact-head CI run #52928206981 passed; post-merge `main` run #52928271273 passed. Added `TrustedHostProductionPipelineService` with trusted inventory loading, constructor-injected runner, registered-project quota-ledger binding and actor/context revalidation before provider callbacks. PR #104 then added a 20-worker concurrency regression: exactly ten 10 MB runs were admitted against the final 100 MB of capacity, ten were rejected before callbacks, and all admitted reservations committed without overbooking. Exact-head CI run #52928523902 and post-merge `main` run #52928589007 passed.


## Trusted-host identity and assertion security

The trusted-host boundary has one composition path: a deployment-owned
session validator returns a typed HostSessionIdentity; the boundary issues a
short-lived project-scoped HMAC assertion; the storage side verifies the
signature and claims a durable create-only replay marker in a dedicated
security-state repository. Secret lookup runs on every key access, allowing
old/new key overlap during rotation and immediate revocation through the
secret manager's active-key policy.

The callback session adapter is intentionally not an OIDC implementation.
Its deployment callback must validate the real session/token using the chosen
identity-provider SDK, including provider-specific signature, issuer, audience,
expiry, nonce/state and revocation/session checks. Never construct
HostSessionIdentity from request JSON, user-supplied headers or an unverified
JWT decode. The secret callback must read a secret manager; do not store HMAC
keys in this repository. Use a separate, least-privilege GitHub security-state
repository for replay markers, with retention beyond assertion expiry plus
clock-skew allowance. GitHub-backed replay writes are durable create-only
claims, not a substitute for a general transactional database.
