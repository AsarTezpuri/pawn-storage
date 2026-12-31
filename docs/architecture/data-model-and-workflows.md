# StorageMason-TS Data Model and Workflows

**Status:** Architecture companion document for Loop 001  
**Date:** 2026-12-29

This document translates the architecture baseline into an initial data contract. It is not runtime code and does not authorize production asset operations.

## 1. Ownership boundaries

| Record | Authoritative location | Notes |
|---|---|---|
| Project registration/configuration | `StorageMason-TS` | Engine-level registration; no secrets |
| Asset record | Respective project asset repository | One project cannot read another project's records |
| Asset binary | Respective project asset repository | Current file only is counted in logical quota |
| Search index | Respective project asset repository | Derived and rebuildable |
| Preview derivative | Respective project asset repository | Counts toward logical quota |
| Audit events | Respective project asset repository | Append-only by normal application operations |
| Engine schemas and code | `StorageMason-TS` | Shared across projects |

## 2. Initial repository layout

Use sharded paths; do not put every asset or record in one directory. GitHub's Contents API directory listing has a 1,000-entry ceiling, so shallow but bounded shards are preferred.

Illustrative layout:

```text
ResourceMason-TS/
  assets/
    2026/
      12/
        29/
          ts-th.fu.mo.ni-bg-img-2912.0001.webp
  registry/
    records/
      2026/
        12/
          ts-th.fu.mo.ni-bg-img-2912.0001.json
    indexes/
      by-story/
      by-upload-date/
      by-status/
      by-checksum/
    state/
      project-state.json
      serial-counters/
  previews/
    2026/
      12/
        29/
          ts-th.fu.mo.ni-bg-img-2912.0001.webp
  audit/
    2026/
      12/
        events-0001.jsonl
```

This is a logical layout proposal. Exact shard sizing and whether indexes are JSON, JSONL or another format must be validated in the prototype. Indexes are never the sole source of truth.

## 3. Project registration record

The central project registration should contain:
- `project_id`: immutable internal identifier.
- `project_code`: short Asset ID prefix, unique across registered projects.
- `asset_repository`: owner and repository name.
- `default_branch`: configured asset branch.
- `timezone`: IANA timezone used to derive DDMM upload date.
- `quota_bytes`: integer hard limit.
- `warning_thresholds_bytes`: ordered integer thresholds.
- `allowed_purpose_codes`: enabled purpose catalogue entries.
- `allowed_file_type_codes`: enabled file-type catalogue entries.
- `status`: active, suspended or archived.
- `config_schema_version`: configuration compatibility version.

Repository identity must be validated against the authenticated GitHub account/app before every privileged operation. A project registration must not contain access tokens or secrets.

## 4. Story registration record

A story record should contain:
- `story_code`: permanent code used in Asset IDs.
- `current_title`: current display title.
- `title_history`: prior titles with effective timestamps.
- `created_at` and `updated_at`.
- `status`: active, archived.

The initial Story Code is formed from the first two letters of each normalized title word, separated by dots. Normalization, punctuation handling, non-Latin titles and collisions must be deterministic and tested. Once assigned, the Story Code is immutable. A title change updates title metadata only.

## 5. Asset record contract

Illustrative JSON record:

```json
{
  "schema_version": 1,
  "asset_id": "ts-th.fu.mo.ni-bg-img-2912.0001",
  "project_id": "talesmith",
  "scope": {
    "kind": "story",
    "story_code": "th.fu.mo.ni"
  },
  "purpose_code": "bg",
  "file_type_code": "img",
  "original_filename": "moonlit-village.webp",
  "stored_filename": "ts-th.fu.mo.ni-bg-img-2912.0001.webp",
  "mime_type": "image/webp",
  "extension": ".webp",
  "size_bytes": 2481930,
  "sha256": "hex-encoded-sha256",
  "uploaded_at": "2026-12-29T01:30:00+05:30",
  "upload_date_local": "2026-12-29",
  "original_created_at": null,
  "repository_path": "assets/2026/12/29/ts-th.fu.mo.ni-bg-img-2912.0001.webp",
  "preview_path": "previews/2026/12/29/ts-th.fu.mo.ni-bg-img-2912.0001.webp",
  "preview_size_bytes": 183420,
  "status": "active",
  "duplicate": {
    "exact_group_id": null,
    "similarity_review": "not_checked"
  },
  "dependencies": [],
  "operation_id": "opaque-idempotency-key",
  "created_at": "2026-12-29T01:30:00+05:30",
  "updated_at": "2026-12-29T01:30:00+05:30",
  "revision": 1
}
```

The example checksum is a placeholder, not a valid digest for the illustrative file. Preview derivatives carry their own integer `preview_size_bytes`; when `preview_path` is null, `preview_size_bytes` must also be null. Both primary and preview bytes count toward logical quota. Nullable fields must be explicit according to the schema. Do not store expiring GitHub download URLs as authoritative asset locations; store repository-relative paths and resolve fresh download links when needed.

## 6. Asset ID generation algorithm

Given a validated project, scope, purpose, file type and upload timestamp:

1. Resolve the project's IANA timezone.
2. Convert the upload instant to project-local date.
3. Format the date segment as DDMM.
4. Build the counter key from project ID + Story Code (or `sh`) + purpose + file type + local upload date.
5. Reserve the next sequence under the per-project single-writer queue.
6. Format the sequence as at least four digits (0001, 0002, ...); do not truncate larger values.
7. Persist the reservation and operation ID before publishing the asset.
8. Never reuse a committed Asset ID, including after Trash or permanent deletion.

If an operation fails before an ID is committed to an asset record, its sequence may be skipped. Gaps are acceptable; reuse is not. This prevents ambiguous reuse after uncertain network outcomes.

## 7. Upload state machine

```text
RECEIVED
  -> VALIDATED
  -> QUOTA_RESERVED
  -> ID_RESERVED
  -> FILE_COMMITTED
  -> CHECKSUM_VERIFIED
  -> REGISTRY_COMMITTED
  -> ACTIVE

Any uncertain or failed intermediate state
  -> RECONCILIATION_REQUIRED
  -> ACTIVE (only after verification)
  -> FAILED (with reservation released when safe)
```

The user-facing operation reports success only after the file and authoritative registry record are verified. Retries with the same operation ID must return/reconcile the same operation rather than create a second asset.

## 8. Quota calculation

```text
measured_bytes = sum(size_bytes for quota-bearing current files
                     whose status is active or trash)
reserved_bytes = sum(valid in-flight upload reservations)
effective_usage = measured_bytes + reserved_bytes
remaining_bytes = max(0, quota_bytes - effective_usage)
```

The calculation must be reconciled against current repository files. A stale derived index cannot be allowed to undercount usage. Quota reservations expire only after the associated operation is confirmed failed/abandoned; expiry must trigger reconciliation before capacity is released if commit outcome is uncertain.

## 9. Trash and deletion state machine

```text
ACTIVE
  -> TRASH_PENDING
  -> TRASH

TRASH
  -> RESTORE_PENDING
  -> ACTIVE

TRASH
  -> PERMANENT_DELETE_PENDING (explicit creator approval + dependency check)
  -> PERMANENTLY_DELETED (after remote deletion is verified)
```

A failed remote operation remains pending/reconciliation-required. Do not mark an asset permanently deleted before the remote file deletion and registry transition are verified. The audit event and tombstone should preserve the Asset ID and deletion metadata so the ID is never reused.

## 10. Duplicate review

- SHA-256 equality creates an exact-duplicate candidate group.
- Perceptual similarity creates a visual-review suggestion only.
- Every file retains its own Asset ID and record.
- Creator selection is required before any duplicate is moved to Trash.
- Similarity scores must not be presented as proof of identity.

## 11. Date-based search and cleanup

The DDMM segment is convenient for display and coarse matching, but it omits year. All date filtering and relative phrases such as "last month" must use the full `uploaded_at` timestamp and the project's timezone.

A bulk cleanup operation must:
1. Resolve the requested date range using the project timezone.
2. List exact matching assets.
3. Show active/trash status, sizes, duplicate groups and dependencies.
4. Require explicit creator confirmation.
5. Move approved assets to Trash first.
6. Require a separate explicit approval for permanent deletion.

Never implement "delete last month's assets" by matching only the four-digit DDMM segment.

## 12. Dashboard actions and audit events

Every mutation must produce an audit event containing:
- Event ID and operation ID.
- Project ID and actor identity.
- Action and target Asset ID/config key.
- Timestamp.
- Before/after values where safe and relevant.
- Reason or confirmation context.
- Outcome and error/reconciliation state.

The dashboard's measured usage display is read-only derived data. Owner actions may change quota configuration; managers may perform permitted asset operations. Any manual reconciliation is a recorded correction workflow, not an arbitrary override of measured bytes.

## 13. Required tests before production writes

- Story Code normalization, punctuation and collision handling.
- Asset ID format and date/timezone boundary cases.
- Independent serial counters for purpose/type/date combinations.
- Concurrent allocation with no duplicate IDs.
- Idempotent retries after ambiguous commit outcomes.
- Quota reservations under concurrent uploads.
- Active and Trash quota accounting; permanent deletion releases quota only after verification.
- SHA-256 exact duplicate detection vs perceptual review.
- Project isolation and repository mapping enforcement.
- Registry index rebuild and missing/orphan file reconciliation.
- Dependency-protected Trash/permanent deletion.
- Bulk date filtering across year boundaries and timezone boundaries.
- Rate-limit handling and bounded retry behavior.


Every stored preview has both a byte length and SHA-256 digest in the authoritative AssetRecord. A preview path without its size or digest is invalid; when no preview exists, both metadata fields must be null. Lifecycle move/restore verification compares the remote preview against these registered values just as it compares the original binary.
