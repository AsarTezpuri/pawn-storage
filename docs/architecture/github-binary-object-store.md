# GitHub binary object store contract

GitHubContentsBinaryObjectStore stores binary objects in a project asset repository using the GitHub Contents API and Git Blobs API.

## Contract

- The host supplies an authenticated transport. StorageMason-TS never reads, stores, prints, or refreshes credentials.
- Paths are canonical repository-relative POSIX paths; traversal, absolute paths, backslashes, NUL bytes and .git paths are rejected.
- Objects are create-only. The Contents API write omits sha; an existing path is treated as a conflict and is never overwritten.
- After a successful create response, the store reads the remote blob back and verifies byte length and SHA-256.
- A transport failure during create is ambiguous. The store does not retry; the caller must inspect the path and compare exact size/hash evidence before deciding what to do.
- Reads use the Git Blobs API so binary content can be retrieved even when the Contents API omits inline content for larger files.
- Deletes first inspect the remote bytes, require an exact expected SHA-256 match, and then issue a Contents API delete guarded by the remote Git blob SHA.
- The current API path is limited to 100 MB per object. GitHub repository and API limits still apply.

## Security and operational boundary

The transport is responsible for HTTPS, authentication, token scope, secret redaction, bounded timeouts and rate-limit handling. Use a narrowly scoped host-provided token with only the repository permissions required for the intended operation. Do not put tokens in project config, asset metadata, operation envelopes, logs or Git history.

This adapter is not a distributed lock, multi-document transaction or quota authority. Upload orchestration must reserve quota before calling create, settle only after read-back verification, and retain the reservation for ambiguous outcomes until reconciliation. A single trusted host process remains the mutation boundary until cross-process coordination is designed and tested.

The adapter's tests use a scripted in-memory HTTP-contract simulator. They do not call GitHub, require credentials, initialize a production repository or write production assets. Production use remains disabled until the host authentication/security boundary and controlled initialization are explicitly completed.


## Authoritative remote absence proof

Permanent deletion must not treat a delete acknowledgement or generic 404 as proof. The GitHub adapter first establishes authenticated access to the exact repository using the repository metadata endpoint, then performs an exact Contents lookup for the object at the configured branch. Only a 404 carrying a provider request reference after that access probe produces BinaryObjectAbsenceEvidence. Permission errors, rate limits, timeouts, transport failures, malformed responses, and 404 responses without a request reference remain unknown and fail closed. An existing object raises a distinct still-present error. Original and preview objects require separate evidence.


## Lifecycle object executor

The lifecycle object executor performs create/read-back/delete moves with registered byte-length and SHA-256 checks. It treats ambiguous create/delete responses as unknown until an exact read-back or authenticated absence probe resolves them. Replays reconcile source and destination first: a matching destination plus verified source absence is accepted as the completed move; a conflicting destination or missing source and destination is rejected. Permanent deletion returns typed role-bound absence evidence. Original and preview are executed independently and the operation coordinator must treat them as one logical lifecycle unit.
