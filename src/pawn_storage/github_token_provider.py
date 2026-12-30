"""Deployment-secret-store adapter for GitHub API access tokens."""

from __future__ import annotations

from collections.abc import Callable


class CallbackGitHubTokenProvider:
    """Fetch a current GitHub token from an injected protected runtime source.

    The callback runs for every request; tokens are never cached. The callback
    should retrieve a least-privilege token from the deployment's approved
    secret or identity system. Missing, invalid, or unavailable credentials
    fail closed and are never replaced with an environment or local fallback.
    """

    def __init__(self, lookup: Callable[[], str | None]) -> None:
        if not callable(lookup):
            raise ValueError("lookup must be a callable token-secret lookup")
        self._lookup = lookup

    def get_token(self) -> str | None:
        """Return the current token, or None when lookup is unavailable/invalid."""
        try:
            token = self._lookup()
        except Exception:
            # Secret-store outages must prevent the authenticated request.
            return None
        if not isinstance(token, str) or not token.strip():
            return None
        if any(character in token for character in "\\r\\n"):
            return None
        return token.strip()
