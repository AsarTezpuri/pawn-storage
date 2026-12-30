# Trusted-host actor security composition

build_trusted_host_actor_security constructs a matched HMAC assertion issuer and verifier-backed TrustedHostActorAuthenticator from the same key resolver, host issuer, audience, key ID and compatible lifetime policy. It prevents common wiring drift such as different audiences or an issuer lifetime longer than the verifier accepts.

The returned TrustedHostActorSecurity exposes the issuer for use only after upstream host authentication and the authenticator for protected engine entrypoints. The replay guard is required and must be atomic/durable in deployment. The key resolver must be backed by a protected secret manager. Neither is created implicitly or replaced by an in-memory fallback.

This factory does not authenticate users, validate IdP tokens/sessions, authorize roles/project membership, provision secrets, or configure production repositories. Those remain explicit host/deployment responsibilities. No credentials or live integrations are included.
