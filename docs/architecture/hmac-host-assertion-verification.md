# HMAC trusted-host actor assertion contract

This module provides a concrete proof verifier behind the existing trusted-host
actor-authentication protocol. It does not implement an identity provider,
secret manager, key rotation service, or durable replay database.

## Signed claims

The HMAC-SHA256 signature covers assertion ID, actor issuer and subject,
project ID, issued-at and expiry timestamps, authentication method, trusted-host
issuer, intended audience, and key ID. Claims are serialized as canonical
UTF-8 JSON with sorted keys, compact separators, and UTC ISO-8601 timestamps.
The proof reference remains audit/trace metadata and is not a credential.

## Verification rules

- Expected trusted-host issuer and audience are pinned by verifier config.
- The key resolver is queried by key ID on every verification.
- HMAC comparison uses a constant-time comparison.
- Keys shorter than 256 bits are rejected.
- Assertions longer than the configured maximum lifetime are rejected.
- A replay guard must atomically and durably claim assertion IDs until expiry.
- Unknown keys, invalid signatures, wrong claims, replay, and adapter failures
  fail closed through the existing authenticator.

## Deployment boundary

The key resolver must use deployment-owned secret management and rotation.
The replay guard must use an atomic durable store; a process-local set is not
sufficient. Test doubles in the test suite are not production adapters.

This is a symmetric HMAC trust model: assertion issuer and verifier share key
material. Deployments requiring separate signing and verification keys can
implement an asymmetric verifier behind the same proof-verifier protocol.

No production credentials, live provider writes, project initialization, or
TaleSmith integration are included.
