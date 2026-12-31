# Trusted-host assertion operations

This runbook covers the deployment-owned parts of the host identity boundary.
The library supplies adapters and fail-closed composition; it does not provision
an identity provider, secret manager, GitHub App, or production credentials.

## Required deployment components

1. **Identity provider/session SDK.** Implement the callback accepted by
   `CallbackHostSessionValidator`. Validate the actual opaque host session
   against the provider, not user-supplied identity fields. Enforce the
   provider's signature/JWKS rules, exact issuer and audience/client ID,
   expiration and not-before, nonce/state where applicable, token/session
   revocation, tenant/organization restrictions and authentication strength
   required by the application. Return `HostSessionIdentity` only after every
   required check succeeds. Do not return an identity decoded from an
   unverified JWT.
2. **Secret manager.** Implement `secret_lookup(key_id)` using a workload
   identity or equivalent non-interactive credential. It must return raw key
   bytes for an active key ID and return `None` for unknown/revoked IDs. It
   must not read keys from source control, request parameters, logs, or a
   project asset repository.
3. **Replay-state repository.** Configure a dedicated private repository and
   branch for replay markers. The injected GitHub transport must be
   authenticated with narrowly scoped Contents access to that repository.
   Do not point the replay guard at ResourceMason-TS or another user's project data.
   Protect the repository and restrict write access to the trusted host
   workload. The marker create is a durable create-only operation; a duplicate
   or uncertain write must deny authentication.
4. **Trusted host.** Keep the host issuer and audience fixed in deployment
   configuration. Keep assertion lifetimes short (default two minutes and
   never above the verifier's configured five-minute ceiling). Use a
   synchronized, timezone-aware system clock.

## HMAC key creation and rotation

- Generate at least 32 cryptographically random bytes using the approved
  secret manager/KMS workflow. Store the value under a new immutable key ID,
  such as `host-assertion-2027-01`. Never commit key material or put it in
  application configuration files.
- Publish the new key to the secret manager before changing the trusted
  host's configured signing key ID. Verify that the key resolver can retrieve
  the new key from the running workload identity.
- Switch assertion issuance to the new key ID. Keep the previous key
  available for verification during the overlap window so assertions already
  issued remain verifiable.
- Keep the overlap at least the maximum assertion lifetime plus the maximum
  accepted clock skew and deployment propagation allowance. With a five-minute
  maximum assertion lifetime, a five-minute overlap is only a floor when
  clock skew and rollout time are effectively zero; choose a longer measured
  window in real deployments.
- After all old-key assertions must have expired, remove the old key from the
  resolver's active lookup. Because lookup is performed on every call, removal
  takes effect without restarting the process. Verify old-key assertions are
  rejected and new-key assertions still verify.
- For suspected compromise, revoke the affected key immediately. This
  intentionally invalidates outstanding assertions signed by it. Issue with
  a fresh key ID; do not restore the compromised key to reduce user friction.
- Never reuse a retired key ID for different key bytes. Retain non-secret
  rotation audit records (key ID, activation/revocation timestamps, operator
  and change reference), never the key value.

## Replay marker retention and recovery

Replay IDs are random assertion identifiers; marker paths use SHA-256-derived
names. Keep markers until the assertion expiry plus the maximum accepted
clock skew and a cleanup safety margin have passed. Do not delete markers on
an arbitrary age threshold. The verifier checks assertion validity before
claiming replay state, and a replay claim that is already present is rejected.
If GitHub is unavailable, rate-limited, permission-denied or returns an
ambiguous response, authentication fails closed; do not retry the same
assertion automatically. The caller should obtain a fresh host assertion after
the underlying condition is resolved.

## Pre-production acceptance checklist

- [ ] Identity-provider callback validates real sessions with provider SDK;
      forged, expired, wrong-issuer, wrong-audience and revoked sessions fail.
- [ ] Callback never derives CreatorIdentity from request JSON or unverified
      token decoding.
- [ ] Secret lookup runs under workload identity, returns at least 32 bytes,
      supports overlapping key IDs and immediately rejects revoked IDs.
- [ ] No HMAC key material exists in Git history, logs, CI output or asset repos.
- [ ] Replay repository is private, dedicated, branch-pinned and least-privilege.
- [ ] Duplicate replay claims, provider outages, rate limits and uncertain
      create acknowledgements all fail closed.
- [ ] Clock synchronization and the maximum accepted skew are documented.
- [ ] Rotation and emergency revocation have been exercised in a staging
      deployment with audit evidence.
- [ ] Production host invokes the boundary before any storage operation and
      revalidates actor/project scope immediately before protected writes.

Passing repository tests does not satisfy these deployment checks. Production
activation remains blocked until the host supplies and validates these
environment-specific components.
