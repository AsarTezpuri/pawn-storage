# Trusted-host project registration resolution

## Purpose

TrustedHostProjectResolver is the read-only boundary between trusted-host deployment configuration and a project registration stored in the project's repository. It resolves one configured project for each protected operation.

## Trusted-host pinned configuration

The deployment must pin:
- stable project_id;
- asset repository owner and repository name;
- default branch;
- the authoritative registration-store location and authenticated transport.

The owner/repository/branch values are independent trusted-host configuration. They are not copied from an upload request and are not accepted blindly from the registration document.

## Resolution sequence

1. Call load_active() at the start of each new protected operation.
2. Load the authoritative registration through the injected GitHubContentsRegistrationStore.
3. Fail closed if the registration is missing, malformed, unreadable, or returned in an unexpected wrapper.
4. Require exact project ID and exact asset repository owner/name/branch match against the trusted-host allowlist.
5. Require status=active; suspended and archived projects cannot start new operations.
6. Return an immutable TrustedHostProjectContext containing the validated registration, registration blob SHA, and trusted-host load timestamp.

The resolver does not cache registrations. Re-loading for each new operation ensures a later suspension/archive is observed by the next operation. An in-flight operation still follows the existing single-writer/recovery contract; this resolver does not claim distributed revocation or locking.

## Context freshness

TrustedHostProjectContext.assert_fresh() allows a host adapter to enforce a bounded age before using a previously loaded context. It rejects future-dated contexts and contexts older than the caller's configured maximum age. Prefer resolving immediately before the operation instead of relying on a cached context.

## Security and scope

- The resolver is read-only; it never initializes a project or writes registration files.
- It does not manage credentials. The injected registration store's transport must be authenticated by the trusted host.
- It does not implement an identity provider. Actor assertions continue through TrustedHostActorAuthenticator.
- It does not provide a distributed lock. Initial deployment remains single-writer per project.
- It does not authorize production initialization or destructive live operations.
