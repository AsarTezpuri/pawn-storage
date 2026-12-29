# GitHub Contents assertion replay guard

The HMAC assertion verifier requires an atomic, durable single-use assertion-ID
claim. This adapter implements that contract with create-only GitHub Contents
API writes in a deployment-pinned repository and branch.

Each assertion ID is SHA-256 hashed into a deterministic repository-relative
path. The immutable marker records the assertion ID and expiry. The ID itself
is not exposed in the path. A create conflict (HTTP 409/422) means the assertion
was already claimed and returns false.

Ambiguous transport outcomes and missing write acknowledgements fail closed:
the adapter does not retry, read-after-write infer success, or accept an
uncertain claim. This can reject a legitimate assertion after a lost response,
which is intentional; the caller can obtain a fresh assertion ID.

The repository/branch must be pinned by trusted-host deployment configuration
and write access restricted to trusted-host components. Markers are retained
as immutable audit evidence; expiry does not automatically delete them. A
separate reviewed retention/compaction policy is required before cleanup.

This adapter is not a distributed lock and does not make the storage engine
multi-writer safe. GitHub Contents API rate limits and branch update contention
can cause safe false-negative claims. No production credentials or live writes
are included in tests.
