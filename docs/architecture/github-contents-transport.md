# Authenticated GitHub Contents HTTP transport

## Purpose

`GitHubContentsHTTPTransport` is the standard-library HTTP implementation of the shared `ContentsTransport` contract used by the repository's GitHub-backed persistence adapters. It is an adapter, not a credential manager or identity provider.

## Runtime credential boundary

The host injects either a callable token provider or an object exposing `get_token()`:

```python
from pawn_storage import GitHubContentsHTTPTransport, GitHubContentsRegistrationStore

transport = GitHubContentsHTTPTransport(
    token_provider=secret_provider.get_github_token,
)

registration_store = GitHubContentsRegistrationStore(
    owner=trusted_config.registration_owner,
    repository=trusted_config.registration_repository,
    path=trusted_config.registration_path,
    branch=trusted_config.registration_branch,
    transport=transport,
)
```

The token provider is called for every HTTP request. It should retrieve a currently valid, least-privilege credential from the host's approved secret/identity system. The transport does not read environment variables, persist credentials, rotate credentials itself, or print tokens. Credential provisioning, revocation, and rotation remain deployment responsibilities.

Grant access only to the repositories and operations required by the deployment. The binary store's exact-absence proof also probes the repository metadata endpoint, so the runtime credential must be able to read the target repository's metadata as well as the required Contents API paths.

## Request restrictions

- HTTPS only; the host must be exactly `api.github.com`.
- Only repository API paths are accepted; unsafe path traversal, user-info, unexpected ports, fragments, and malformed URLs are rejected.
- Redirects are rejected so an authenticated request is never forwarded to a redirect target.
- Supported methods are GET, PUT, and DELETE.
- The GitHub API version header is pinned by the transport.
- HTTP errors are mapped to `ContentsHTTPError`; the provider request ID is retained when available.
- Network/timeout failures are surfaced as `ContentsTransportError`. The transport does not retry automatically.

## Ambiguous writes and recovery

A timeout or connection loss can occur after GitHub has accepted a write. Therefore the transport never retries a request on its own. The calling storage workflow must inspect the exact remote path and compare expected content/hash or durable state before deciding whether to resume, release a reservation, or require reconciliation. Do not wrap this transport in a generic automatic retry policy for PUT or DELETE.

## Validation boundary

The transport's tests use a mocked opener. Integration tests additionally run the real registration, binary-object, and audit stores against a stateful mocked Contents/Blobs API. These tests validate request construction, token injection, conditional updates, read-back, delete/absence verification, and idempotent audit append without production credentials or live repository writes.

Passing mocked tests does not prove a production token's permissions, GitHub App installation configuration, live provider behaviour, or deployment secret handling. Those remain explicit release gates.


### Callback-backed token provider

`CallbackGitHubTokenProvider` adapts a deployment-owned secret lookup to the transport's `get_token()` contract:

```python
from pawn_storage import CallbackGitHubTokenProvider, GitHubContentsHTTPTransport

runtime_tokens = CallbackGitHubTokenProvider(secret_manager.read_github_token)
transport = GitHubContentsHTTPTransport(token_provider=runtime_tokens)
```

The callback is invoked for every request; no token is cached. Missing, malformed, or unavailable credentials return no token, causing the transport to fail closed before making the HTTP request. The adapter does not select a secret manager, authenticate users, mint GitHub tokens, or replace deployment-owned rotation and permission controls.
