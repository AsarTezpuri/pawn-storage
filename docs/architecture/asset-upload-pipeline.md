# Asset upload pipeline

## Scope

The `AssetUploadCoordinator` joins the existing project registration, Asset ID allocator, quota admission ledger, binary object store, and authoritative asset-record store. It is a single-writer recoverable sequence, not a distributed transaction.

The trusted host supplies:
- An authoritative, already-loaded `ProjectRegistration` with `status=active`.
- The project's `AssetIdAllocator` and `QuotaAdmissionService`.
- A binary store bound to that project's repository and branch.
- A record-store resolver and binary-path resolver.
- A fresh, verified `MeasuredUsageSnapshot`.

The engine validates project status, enabled purpose/file-type codes, quota-ledger project identity, and the binary/record stores' owner, repository, and branch against the registration. Resolved paths must remain under the registration's required paths. The complete registry record is validated before any binary write. It does not accept credentials or initialize production repositories.

## Ordered upload sequence

1. Validate request metadata and content; derive the local upload date using the registered IANA timezone.
2. Persist one quota reservation for the combined original + preview byte count. The logical asset is reserved as one quota unit.
3. Persist the date-scoped Asset ID reservation. Serial values are never reused.
4. Resolve safe original, optional preview, and record destinations. Generate the registry `stored_filename` by appending the canonical Asset ID to the requested filename while preserving its extension; this makes names unique within a project even when prompts or source filenames repeat. The original source name remains separately preserved in `original_filename`.
5. Create each binary object without overwriting. Verify exact byte count and SHA-256. If a create acknowledgement is ambiguous or the path already exists, inspect the exact path; only matching bytes count as verified.
6. Create the authoritative `AssetRecord` only after every binary object has been verified.
7. If the registry create acknowledgement is lost, read back the record and accept recovery only when the complete record matches exactly and has a valid blob SHA.
8. Commit the combined quota reservation with evidence linking the Asset ID, original/preview hashes, and registry blob SHA.

## Failure handling

| Failure point | Behaviour |
|---|---|
| Request validation or quota admission | No Asset ID or binary write is attempted. |
| Asset ID/path preflight | Reservation is released only because no binary write has begun. The serial remains consumed if it was already allocated. |
| Binary create/verification uncertainty | Keep the full combined reservation in `reconciliation_required`; do not create the registry record or automatically delete any object. |
| Registry write/read-back uncertainty | Keep the full reservation in `reconciliation_required`; preserve verified binaries for manual reconciliation. |
| Quota settlement uncertainty after registry commit | Return a reconciliation-required error; the record and binaries remain intact. |

A retry with an existing unresolved reservation is blocked. A resolved operation ID cannot be reused. This intentionally favours quota safety and no duplicate writes over automatic retry convenience.

## Quota snapshot accounting

A committed upload can exist in the quota ledger before the next inventory scan reflects it. Admission therefore counts:
- all reserved and reconciliation-required bytes; and
- committed reservation bytes whose resolution timestamp is equal to or later than the supplied snapshot's `verified_at`.

A later verified inventory snapshot supersedes those committed deltas. Equal timestamps are counted conservatively to avoid under-admission.

## Explicit limitations

- The coordinator does not claim cross-process or multi-host locking. The deployment must preserve the approved single-writer-per-project boundary.
- It does not automatically compensate by deleting partially uploaded binaries.
- Unresolved operations currently require explicit reconciliation; automatic upload-envelope replay is a separate future milestone.
- The path resolvers are trusted-host configuration. They must map each Asset ID to unique, project-local paths. Registry `stored_filename` values are likewise made unique from the project-scoped Asset ID; original filenames remain provenance metadata.
- Production initialization, credentials, and live destructive operations remain outside this module.
