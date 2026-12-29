# Trusted-host project registration resolution

## Purpose

TrustedHostProjectResolver is the read-only boundary between trusted-host deployment configuration and a project registration stored in the project's repository. It resolves one configured project for each protected operation.

## Trusted-host pinned configuration

The deployment must pin:
- stable project_id;
- asset repository owner and repository name;
- default branch;
- the authoritative registration-store location (repository owner, repository name, branch, and exact registration path) and authenticated transport.

The owner/repository/branch/path values are independent trusted-host configuration. They are not copied from an upload request and are not accepted blindly from the registration document. TrustedHostProjectResolver verifies that the injected registration store itself is configured for those exact coordinates before it ever reads; a correct-looking registration document returned from the wrong repository or path is not sufficient.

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


## Authenticated upload entrypoint

TrustedHostAssetUploadService composes the resolver with the existing AssetUploadCoordinator without taking ownership of credentials or provider clients.

For each upload it:
1. requires an AuthenticatedHostActor; raw actor IDs or request-supplied identity strings are rejected;
2. reloads the active project registration and checks the trusted-host context freshness bound;
3. validates actor project scope and expiry;
4. invokes the trusted-host coordinator factory with the validated context;
5. requires the resulting coordinator to carry exactly the resolved registration;
6. rechecks actor validity and context freshness immediately before delegating the upload.

The coordinator factory is trusted application code. It must bind counter, quota, binary, and registry stores to the supplied registration and must not perform provider writes during construction. The existing AssetUploadCoordinator continues to validate the individual store repository/branch bindings and registered path roots before upload side effects.

This entrypoint authenticates project scope, not business roles. If a deployment needs uploader/editor roles, those must be checked by a trusted-host authorization policy before calling this service. No identity provider, token storage, or credential transport is implemented here.


## Authenticated lifecycle entrypoint

TrustedHostLifecycleService applies the same boundary to lifecycle operations:
- requires an AuthenticatedHostActor;
- resolves the active registration for each operation;
- checks context freshness and actor project scope/expiry before and after adapter construction;
- requires the lifecycle coordinator's project_id and project_registration to match the resolved context exactly;
- supplies the trusted-host clock timestamp to execute rather than accepting a caller-controlled operation time.

The coordinator factory must bind the record, envelope, binary-object, and audit stores to the resolved project's repository and branch, and configure the registered creator approval verifier from trusted registration state. The entrypoint does not grant uploader/editor roles; deployments must apply their own trusted-host authorization policy before delegation.
