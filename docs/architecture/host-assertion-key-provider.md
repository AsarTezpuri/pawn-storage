# Runtime host assertion key provider

CallbackHostAssertionKeyResolver adapts a deployment-owned secret-manager lookup to the HostAssertionKeyResolver protocol. It does not read environment variables, files, repository contents, or request payloads, and it never stores key material in the engine.

The supplied lookup callback is invoked for every key ID. This avoids in-process caching so rotation and revocation take effect on the next verification attempt:

1. Rotation: publish a new key under a new key ID and configure the assertion issuer to sign with that ID. Keep the previous key active only for the maximum outstanding assertion lifetime and any explicitly chosen overlap.
2. Retirement: remove the old key ID from the secret manager after the overlap window.
3. Revocation: remove or disable a compromised key ID immediately. The resolver returns no key and verification fails closed.
4. Outage: secret-manager exceptions, missing keys, non-byte values, and keys shorter than 256 bits all resolve to None; there is no local fallback.

The deployment callback is responsible for authenticating to the secret manager, enforcing secret access policy, and returning raw key bytes only to the trusted verifier. Use a managed identity/workload identity or equivalent short-lived service credential where available. Never log key material.

The adapter is a provider boundary, not a secret manager. It has no production credentials, provider SDK dependency, or live secret-store integration.
