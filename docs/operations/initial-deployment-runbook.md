# Initial deployment and recovery runbook

**Status: preparation only — not an authorization to initialize production.**

This runbook records the operational boundary for the first GitHub-backed, single-writer deployment of `StorageMason-TS`. The engine is not production-ready until the release gates at the end of this document have been completed and explicitly reviewed.

## 1. Operating model

- `StorageMason-TS` is a reusable engine. It does not own a fixed project asset repository.
- Each registered project binds to its own GitHub repository, branch, project ID/code, allowed paths, file types, purpose codes and quota policy.
- For TaleSmith distribution, the TaleSmith installer must create and register a separate asset repository for each user/fork. A recipient should not need to fork or edit the creator's `ResourceMason-TS` repository. That installer integration is still pending.
- The initial deployment is **single-writer per project**. The in-process mutation queue is not a distributed lock and does not coordinate multiple Actions runners or hosts.
- Binary objects are create-only and SHA-256 verified. Ambiguous provider outcomes remain reserved for reconciliation; they must not be blindly retried.

## 2. Deployment prerequisites

Do not initialize a production project until all of these are satisfied:

1. **Project repository:** a dedicated repository exists for the project/user, with the intended default branch and protected write boundary.
2. **Project registration:** the trusted registration binds the exact owner, repository, branch, project ID/code, required path roots, allowed purpose/file-type codes and quota policy.
3. **Runtime token:** a deployment-owned token provider supplies a fresh token per request. Grant only the repository access and operations required. The absence-proof flow also needs authenticated repository-metadata access. Never commit tokens or secrets to source.
4. **Trusted identity:** the host authenticates the user's session/identity before issuing a short-lived HMAC assertion. The verifier must enforce issuer, audience, project scope, actor, key ID, bounded lifetime and one-time assertion ID.
5. **Key and replay storage:** connect the callback-backed key resolver and create-only replay guard to deployment-owned secret/replay persistence. Define rotation and revocation before production.
6. **Single-writer enforcement:** inject the same authoritative per-project queue lease into quota admission and lifecycle mutations. The factory accepts a queue-lease factory, but the deployment must supply a real shared single-writer implementation; a process-local queue does not coordinate multiple hosts or Actions runners.
7. **Quota and provider limits:** enforce the logical project quota of 800,000,000 bytes, with warnings at 700,000,000 and 750,000,000 bytes. Reject a single object above the GitHub Contents API limit of 100,000,000 bytes before network I/O. Monitor physical repository size separately; Git history is not included in logical current-asset usage.

## 3. Sandbox validation sequence

Use a dedicated non-production repository and non-production credentials. Do not point these checks at creator or user assets.

1. Register a sandbox project and verify that unregistered or cross-project access is denied.
2. Verify the token provider, metadata access, branch pinning, safe path roots and trusted-host assertion/replay checks.
3. Upload a small original object with and without a preview. Confirm exact bytes, size and SHA-256 by read-back.
4. Confirm the registry record, Asset ID allocation, quota reservation and final quota settlement agree.
5. Attempt an object above 100,000,000 bytes using a preflight test; it must be rejected before a provider request.
6. Exercise retrieval, archive-before-delete and direct permanent deletion in the sandbox. Archive cleanup must reserve the exact ZIP size, verify provider read-back/integrity, settle quota, and only then invoke permanent deletion. Direct permanent deletion remains the separate no-archive path and must require creator approval, dependency checks, and exact absence evidence for each original/preview object. New Trash writes and restore are disabled; legacy historical Trash records may be counted and permanently cleaned up.
7. Inject ambiguous provider, registry, quota-ledger and audit outcomes. Confirm reservations remain outstanding and retries use the same operation ID/event ID only after reconciliation.
8. Confirm the host's single-writer control prevents two independent runners from mutating the same project concurrently.

The automated in-memory suite currently covers these engine contracts, but it does not replace controlled live-provider validation.

## 4. Routine operational checks

Before enabling a project for writes, and during operation, inspect:

- Active asset bytes and any legacy historical Trash bytes against the 700 MB / 750 MB warning thresholds and 800 MB hard limit. New Trash writes and restore are disabled.
- Outstanding or reconciliation-required quota reservations.
- Operations whose last durable checkpoint is not terminal.
- Registry and audit write/read-back errors.
- GitHub API rate-limit responses, secondary-limit responses and repository growth.
- The actual repository size and Git history growth separately from logical asset usage.
- The latest successful CI run for the deployed commit.

At the hard quota, reject new story/pipeline initiation for that project. Do not delete or merge duplicates automatically. Legacy historical Trash records continue to count toward quota until permanently deleted. There is no recycle bin, restore path or new Trash transition.

## 5. Recovery procedure

When an upload or lifecycle operation has an uncertain outcome:

1. Pause new writes for the affected project at the host boundary.
2. Capture the project ID, operation ID, canonical request fingerprint, latest operation-envelope checkpoint and relevant Git commit/blob SHAs.
3. Read the durable operation envelope and determine the highest checkpoint supported by verified evidence.
4. Verify each original and preview binary independently by exact path, size and SHA-256. Do not treat a timeout, permission error, generic 404 or missing request reference as proof of absence.
5. Read the registry record and confirm its exact intended contents and blob SHA.
6. Read the quota ledger. Keep reservations outstanding whenever the binary, registry or quota outcome is uncertain.
7. Check the audit event using its stable event ID. A retry may append only the same immutable event; it must not create a second event for the same operation.
8. Resume only through the engine's reconciliation/recovery path with the same operation identity and canonical fingerprint. A different fingerprint for an existing operation ID must be rejected.
9. Do not manually delete remote objects or release reservations to make a usage report look clear. Permanent deletion still requires creator approval, dependency checks and verified absence for every object.

If evidence remains inconclusive, keep the operation blocked and escalate for manual review.

## 6. Backup and restore status

An independent backup destination and tested export/restore workflow are **not implemented yet**. GitHub commit history is useful version history, but it is not a verified independent backup. Before production:

- choose and authorize a separate backup destination;
- define backup frequency, retention, encryption/access controls and quota accounting;
- implement an export and restore procedure;
- test restoration into a sandbox repository and verify every restored object's size and SHA-256;
- document recovery-point and recovery-time expectations.

Do not claim backup readiness until a restore test has passed.

## 7. Production release gates

Production initialization remains disabled until all relevant gates are complete:

- TaleSmith integration against the user-specific project asset repository and ResourceMason-TS contracts, using the trusted storage factory for inventory/quota construction and its lifecycle builder for archive-before-delete wiring.
- Deployment-specific identity/session validation, key/replay persistence, token provisioning, least-privilege review, rotation and revocation.
- Controlled live-provider tests for upload, read-back, conditional mutation, delete and exact absence proof.
- Operational single-writer enforcement at the host/workflow boundary.
- Monitoring, backup/restore and incident procedures tested.
- Creator approval and dependency rules verified at the trusted host.
- Explicit review and authorization of production initialization.

This runbook is a preparation checklist. It does not provision credentials, create production repositories, initialize project data or authorize destructive operations.
