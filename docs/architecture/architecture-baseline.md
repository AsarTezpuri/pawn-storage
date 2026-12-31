# StorageMason-TS Architecture Baseline

**Status:** Historical architecture baseline (Loop 001); implementation has since advanced.  
**Original date:** 2026-12-29  
**Current implementation status:** See the repository-root [`README roadmap`](../../README.md#roadmap-and-execution-tracker) tracker. This document preserves the original decisions and design rationale; it is not a live implementation checklist.

## 1. Purpose

`StorageMason-TS` is one reusable, project-agnostic storage engine. It manages assets for multiple independently registered projects. It is not a TaleSmith-specific implementation and must not require a separate engine copy for each project.

Examples:
- Engine repository: `TasavvurSmith/StorageMason-TS`
- TaleSmith asset repository: `ResourceMason-TS`
- A future Clash of Clans asset repository: `COC-assets`

The engine code and project assets remain separate.

## 2. Repository responsibilities

### 2.1 Engine repository: `StorageMason-TS`

Owns:
- Engine source code and shared schemas.
- Project registration and configuration definitions.
- Storage, registry, quota, validation and dashboard logic.
- Tests, CI, documentation and architecture decisions.
- Standard definitions and migration tooling.

Does not own:
- Project asset binaries.
- Per-project authoritative asset registries.
- Project-specific asset files.

### 2.2 Each project asset repository

Each registered project has its own private asset repository. That repository owns:
- The project's actual asset files.
- Its authoritative asset metadata/registry.
- Project-specific registry indexes and preview derivatives.
- Project-specific storage state required to reconstruct usage.

The engine accesses only the asset repository registered for the requested project. Cross-project access must be denied by default.

## 3. Project registration and configuration

A project must be registered centrally in `StorageMason-TS` before it can use the engine.

Each registration defines, at minimum:
- Stable project ID and project code.
- Asset repository owner/name.
- Repository default branch and required paths.
- Logical quota and warning thresholds.
- Project timezone used for upload-date IDs.
- Enabled asset-purpose and file-type standards.
- Project status (active, suspended, archived).

Initial TaleSmith defaults:
- Project code: `ts`
- Asset repository: `ResourceMason-TS`
- Logical quota: 800 MB = 800,000,000 bytes (decimal MB; enforcement uses integer bytes).
- Warnings: 700 MB and 750 MB.
- Timezone: `Asia/Kolkata`
- At quota: reject new story initiation and pipeline triggers with exact message: `can't initiate due to lack of storage`.
- Do not abruptly terminate already-running pipelines.

Project-specific configuration belongs in the central registration record; asset records and asset registry remain in the respective asset repository. Secrets/tokens must never be committed to either repository.

## 4. Asset identity and naming contract

### 4.1 Format

```text
PROJECT-STORY-PURPOSE-TYPE-DDMM.SERIAL
```

Example:

```text
ts-th.fu.mo.ni-bg-img-2912.0001
```

Meaning:
- `ts`: project code (TaleSmith).
- `th.fu.mo.ni`: permanent Story Code derived from the story title at registration (The Full Moon Night).
- `bg`: asset purpose (background).
- `img`: file type (image).
- `2912`: upload date in DDMM format, using the registered project's timezone.
- `0001`: sequence within the same project + story/shared scope + purpose + file type + upload date.

### 4.2 Serial allocation

Serial numbers are independent for each composite key:
`project + story code (or sh) + purpose + file type + upload date`.

For example, character images and background images have separate sequences; a new upload date starts a new sequence. IDs are never reused after deletion.

Allocation must be atomic. Concurrent uploads must not receive the same ID. The allocator must detect sequence exhaustion rather than wrap or silently reuse a number.

### 4.3 Story Code

- A Story Code is assigned once when a story is registered.
- It is stable and does not change when the display title changes.
- Registry metadata records the current title and title history/aliases.
- The code is not regenerated from a later title edit.
- Code collisions must be detected during registration and resolved before the story is activated.

### 4.4 Shared assets

`sh` represents project-wide shared assets that are not owned by one story, such as logos, reusable templates, intros/outros and reusable common assets.

### 4.5 Standards catalogue

The dashboard must expose a Standards section containing project codes, Story Code rules, purpose codes, file-type codes, date format and serial rules. Codes already used by existing IDs cannot be changed in place; changes require a compatibility/migration plan.

Initial purpose codes discussed:
- `bg`: background
- `ch`: character
- `ob`: object
- `pr`: prop
- `tx`: texture
- `ef`: effect
- `ic`: icon
- `un`: unclassified
- `sh`: shared scope (Story segment)

Initial file-type codes discussed:
- `img`: image
- `vid`: video
- `aud`: audio
- `sub`: subtitle
- `doc`: document
- `prj`: project file

These lists are an initial catalogue, not an exhaustive immutable list. The dashboard must show the canonical definitions.

## 5. Asset registry

The registry in each asset repository is authoritative for that project. The engine repository contains the schema and registry-management logic, not the live project records.

Each asset record should include:
- Asset ID and project ID.
- Story Code or `sh` shared scope.
- Current display title reference where applicable.
- Original filename.
- MIME type, extension and file size in bytes.
- SHA-256 checksum.
- Upload timestamp and full upload date.
- Original file creation timestamp, if available (separate from upload date).
- Purpose and file type.
- Repository-relative asset path.
- Preview/thumbnail reference, if available.
- Exact-duplicate group/reference and perceptual-similarity review hints, if available.
- Status: active, trash or permanently deleted.
- Dependency references.
- Created/updated timestamps and record revision.

Asset IDs are human-readable identifiers. SHA-256 remains the byte-identity and integrity key; the two must not be conflated.

### 5.1 Search index and reconciliation

A searchable index may be maintained for dashboard performance, but it is derived data and must be rebuildable from authoritative asset records. If an index disagrees with authoritative records, reconciliation must repair or report the mismatch rather than silently discard records.

### 5.2 Registry write safety

Registry writes and asset-file operations must be coordinated:
- An asset is not shown as active until the file and registry record are both verified.
- A failed/partial upload must not leave a false active record.
- Concurrent ID allocation and registry mutation require conflict detection and safe retry.
- Retries must be idempotent so a repeated request does not create duplicate assets.
- Concurrent writes to the same GitHub path must be serialized.
- Reconciliation reports missing files, orphan files, invalid metadata and checksum mismatches.

The exact on-disk registry format and index layout remain implementation choices to be validated with repository scale and GitHub API behavior.

## 6. Quota and accounting

Logical quota is calculated from current project asset files, not from Git history.

For each project:
- Hard logical limit: 800 MB.
- First warning: 700 MB.
- Second warning: 750 MB.
- Active assets count.
- Trash assets count.
- Permanently deleted assets do not count.
- Preview derivatives count if stored as files in the asset repository.
- Upload size is checked before acceptance.
- Concurrent uploads reserve capacity before transfer; failed reservations are released.
- Running pipelines are not abruptly terminated when the threshold is reached.
- At the hard limit, new story initiation and pipeline triggers are rejected with the exact configured message.

Usage values are derived from verified asset records/file sizes. Manual dashboard corrections must be auditable and must not silently falsify the underlying file inventory. Quota changes and usage corrections are separate operations.

**Resolved:** 800 MB means exactly 800,000,000 bytes (decimal MB), with warnings at 700,000,000 and 750,000,000 bytes. Store and enforce all sizes as integer bytes; do not reinterpret the limit as MiB.

## 7. Duplicate detection

Two separate signals are required:
- Exact duplicate: SHA-256 equality.
- Visually similar image: perceptual similarity signal, which is only a review hint.

Every asset retains its own Asset ID. The engine flags duplicate candidates and presents them to the creator. It never automatically deletes or merges assets.

## 8. Trash, deletion and recovery

Lifecycle:
1. Active.
2. Trash (recoverable; still counts toward quota).
3. Permanently deleted (only after explicit creator approval; no longer counts toward quota).

Before moving an asset to Trash or permanently deleting it, check dependencies and show the creator affected references. Manual cleanup is the default. No silent automatic cleanup is permitted.

Date-based search can use the DDMM ID segment, but year-aware filtering must use the full upload timestamp in registry metadata. Bulk actions must show the exact matched asset list and dependency state before approval. A request such as “delete last month's assets” must be interpreted using full dates and a review step, never by matching DDMM alone.

## 9. Dependencies

Track references from stories, scenes, production pipelines, templates and other assets where such references are available. Deletion must be blocked or require an explicit dependency-resolution decision when active references exist. An asset used by an active pipeline must not be silently removed.

## 10. Storage dashboard

The dashboard is a management interface over the engine and project registries. It must provide:
- Project-wise usage, remaining quota and threshold warnings.
- Active, Trash, preview and file-type breakdowns.
- Search and filtering by project, story, purpose, type, upload date and status.
- Asset list with image thumbnails, video poster frames and audio/document identification.
- Duplicate review.
- Dependency inspection.
- Restore and creator-approved deletion flows.
- Project quota settings.
- Audited manual correction tools.
- Standards catalogue and project registration status.
- Audit history and reconciliation reports.

Suggested permission levels:
- Owner: full control, including quota changes and permanent deletion.
- Manager: day-to-day asset management within granted permissions.
- Viewer: read-only.

The authentication/identity mechanism for these roles must be selected based on the actual dashboard runtime; roles must not be treated as secure until enforced server-side.

## 11. Audit and security

Record important operations with actor, timestamp, action, target, outcome and reason where applicable. Include uploads, moves, restores, deletion approvals, quota changes, manual corrections, configuration changes and standards changes.

- Private project repositories remain private.
- Unregistered projects have no access.
- Project identity and repository mapping are validated for every operation.
- Credentials are provided through secure runtime secrets, never committed to Git.
- Apply least-privilege repository permissions.
- Do not expose tokens in logs, dashboard output or asset metadata.

## 12. Failure handling and integrity

- Do not report success until the remote file and registry state are verified.
- Handle GitHub conflicts with compare-and-swap/expected-head checks where available.
- Retry transient failures with bounded exponential backoff and respect rate-limit reset/retry-after information.
- Do not retry indefinitely.
- Use idempotency keys or deterministic operation IDs for retried uploads and mutations.
- Run reconciliation after uncertain outcomes.
- Verify SHA-256 when reading or auditing asset integrity.
- Keep a clear failed/pending state for incomplete operations.

## 13. GitHub-specific constraints verified for this baseline

Official GitHub documentation reviewed on 2026-12-29:
- Repository Contents API: directory responses are limited to 1,000 entries; files between 1 MB and 100 MB have restricted response modes; files above 100 MB are unsupported by this endpoint. Create/update and delete content operations must not be run in parallel against conflicting paths.  
  Reference: https://docs.github.com/en/rest/repos/contents
- GitHub blocks regular Git files larger than 100 MiB. GitHub recommends repositories ideally under 1 GB and strongly recommends under 5 GB.  
  Reference: https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github
- Repository limits guidance currently lists a 2 GB push limit, a 100 MB enforced single-object limit (1 MB recommended), and a recommended push rate of 6 per minute per repository.  
  Reference: https://docs.github.com/en/repositories/creating-and-managing-repositories/repository-limits
- Authenticated REST API primary rate limits are generally 5,000 requests/hour for user-authenticated requests, with separate rules for GitHub Apps and Actions tokens; secondary limits also apply.  
  Reference: https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api
- GitHub recommends authenticated requests, avoiding unnecessary concurrent requests, pausing between mutative requests and handling rate-limit responses with backoff.  
  Reference: https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api

These limits mean the 800 MB logical quota is not a guarantee of physical repository storage. Git history can grow beyond current-file usage. A project repository may eventually exceed GitHub's recommended size even while logical current assets remain under 800 MB. This is a material architecture risk to monitor.

## 14. Explicit non-goals for the original Loop 001 design PR (historical)

- No production asset uploads.
- No deletion or cleanup execution.
- No external storage provider.
- No Git LFS adoption decision.
- No assumption that GitHub is unlimited object storage.
- No dashboard deployment or credential setup until its runtime and authorization boundary are defined.
- No runtime storage engine implementation in the architecture-baseline PR.

## 15. Original validation gates before runtime implementation (historical)

1. Confirm the execution/runtime environment for the engine and dashboard.
2. Validate how private asset repositories will be accessed securely by that runtime.
3. Prototype GitHub write/read behavior with non-production test data in a controlled repository, after authorization.
4. Measure repository growth and confirm how logical quota will be surfaced alongside physical repository health.
5. Finalize registry file/index layout and concurrency strategy from the prototype.
6. Define automated tests for ID allocation, quota reservations, duplicate classification, registry reconciliation, dependency protection, Trash accounting and project isolation.

These were gates for beginning runtime implementation. Runtime engine implementation has since begun; the remaining release blockers are tracked in the repository-root README roadmap. Production initialization and destructive live operations remain disabled.


## 16. Architecture review addendum (2026-12-29)

This addendum resolves baseline choices that can be decided without committing to a deployment platform.

### 16.1 Exact quota unit

Use decimal megabytes:
- 1 MB = 1,000,000 bytes.
- Project hard quota = 800,000,000 bytes.
- First warning = 700,000,000 bytes.
- Second warning = 750,000,000 bytes.

All arithmetic uses integer bytes. The dashboard may display both MB and a human-readable binary unit, but enforcement uses the byte values above. This avoids ambiguous MB/MiB comparisons.

### 16.2 What counts toward quota

Count the verified current size of:
- Active asset binaries.
- Trash asset binaries.
- Stored preview/thumbnail/poster derivatives.
- Other project-managed files explicitly classified as quota-bearing.

Do not count:
- Git history or old blob versions no longer referenced by the current asset inventory.
- Registry/index metadata and audit logs in the first quota model (these remain operational repository overhead and must be monitored separately).
- Permanently deleted assets after their deletion is verified.

The dashboard must disclose that logical quota and physical Git repository size are different measurements.

### 16.3 Manual dashboard corrections

Manual controls must not silently replace measured facts.

- Quota limit changes are explicit configuration changes with actor, timestamp and reason.
- Asset metadata/path corrections are audited registry edits.
- Usage reconciliation is a separate audited operation that records a discrepancy and its resolution.
- The measured usage total remains derived from verified current files. A user cannot type an arbitrary usage total that overrides file reality.
- If an exceptional accounting adjustment is ever introduced, it must appear as a separately labelled adjustment, never be blended invisibly into measured bytes.

### 16.4 Initial per-file Git constraint

For the first Git-backed implementation, reject a single asset that exceeds the GitHub Contents API's 100,000,000-byte (100 MB) per-object limit. This is intentionally stricter than GitHub's separate 100 MiB regular-Git file cap. Do not silently split or transform original media. Git LFS is not approved by this baseline; any LFS adoption requires a separate cost/quota and controlled compatibility review. The engine must report a clear actionable error for an oversized file.

This is an initial provider constraint, not a claim that GitHub is ideal for every media workload.

### 16.5 Registry and write coordination

- Treat each project repository as the authority for that project's asset state.
- Use a single-writer queue per project for mutating operations in the initial implementation.
- Use expected-commit/expected-blob checks to detect stale writes; do not use last-write-wins for registry updates.
- Make upload and mutation operations idempotent with operation IDs.
- Keep file publication and registry activation as a recoverable state machine (pending → verified → active); uncertain outcomes go to reconciliation, not success.
- Avoid concurrent mutative REST requests to the same project repository. Respect GitHub retry-after and rate-limit reset headers, and use bounded exponential backoff.

### 16.6 Runtime and dashboard delivery boundary

The repository does not yet establish a trusted always-on server, hosting target, or authentication provider. Therefore:
- Do not put GitHub credentials in browser/client code.
- Do not ship a dashboard that performs privileged GitHub operations directly from the client.
- The first implementation milestone should be a testable engine core and a narrow server-side execution boundary.
- Dashboard UI may be developed against a mocked/local interface, but production dashboard actions remain disabled until server-side identity, authorization, secret handling and deployment are selected and verified.
- Avoid committing to a specific hosting platform in this architecture baseline.

### 16.7 CI status

This paragraph records the CI state at the time of the original architecture review only. It is historical and superseded: the repository now has a GitHub Actions pytest workflow, and implementation PRs are required to pass exact-head CI before merge. Current CI evidence is recorded in the repository-root README roadmap.

### 16.8 Remaining implementation gates

Before enabling production asset writes:
1. Select and document the server-side runtime and deployment boundary.
2. Establish least-privilege credentials for private project repositories.
3. Build a controlled non-production repository prototype for file upload/download, registry commits, concurrent requests and recovery.
4. Verify behavior for files near the chosen 100 MiB regular-Git ceiling.
5. Add automated tests and CI for quota bytes, ID allocation, idempotency, project isolation, reconciliation and deletion safeguards.
6. Measure physical repository growth and define an alert/maintenance threshold separate from logical quota.


## 17. Runtime integration direction

The first engine runtime will be an embedded Python package with a CLI entry point, not a separately hosted storage backend.

Rationale:
- The existing TaleSmith project is Python-based, so the first consumer can integrate the engine in its existing execution environment.
- A Python package keeps the core reusable; other projects can invoke its CLI or integrate through a documented process interface.
- The engine runs inside the consuming project's existing trusted process. It does not require a new external storage provider or a separately operated cloud backend.
- GitHub credentials remain server-side/local-process secrets and are never sent to browser code.
- The dashboard is an optional management interface that talks to the embedded engine through the host application's trusted process boundary. It must not perform privileged GitHub operations directly from client-side code.

Initial implementation direction:
- Python core package in `StorageMason-TS`.
- Explicit GitHub REST/Git data operations; no generic storage-adapter abstraction.
- CLI for diagnostics, registry validation, reconciliation and controlled administration.
- A narrow integration API for host projects.
- Dashboard UI is deferred until the core engine and host integration boundary are tested; it may be embedded in the host application's existing UI or run as a local-only management interface. No public dashboard server is assumed.

This is an integration direction, not a deployment commitment. The first TaleSmith integration must be tested without modifying existing production assets. Other project integrations remain independent registrations and repositories.

## 18. Repository availability note

The earlier repository audit was time-bound and is no longer a current inventory. The approved repository boundary is now `TasavvurSmith/StorageMason-TS` for reusable engine code, `TasavvurSmith/ResourceMason-TS` for TaleSmith-specific assets and registry state, and TaleSmith for application workflows. Do not infer production initialization, asset population, repository visibility, or credentials from repository existence alone; the current README roadmap records which setup and integration gates remain open.
