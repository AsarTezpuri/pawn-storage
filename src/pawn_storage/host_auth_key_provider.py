"""Deployment-secret-store adapter for host assertion signing keys."""

from __future__ import annotations

from collections.abc import Callable

KeyLookup = Callable[[str], bytes | None]


class CallbackHostAssertionKeyResolver:
    """Resolve active assertion keys from an injected secret-management client.

    The callback is invoked on every lookup: no key material is cached. A
    deployment can rotate keys by publishing a new key ID and revoke a key by
    making its lookup return None. The callback must read from a trusted secret
    manager or equivalent protected runtime source.
    """

    def __init__(self, lookup: KeyLookup) -> None:
        if not callable(lookup):
            raise ValueError("lookup must be a callable secret-store lookup")
        self._lookup = lookup

    def get_key(self, key_id: str) -> bytes | None:
        """Return active key bytes, failing closed on missing or invalid secrets."""
        if not isinstance(key_id, str) or not key_id.strip():
            return None
        try:
            key = self._lookup(key_id)
        except Exception:
            # Secret-store outages must deny authentication, never fall back.
            return None
        if not isinstance(key, bytes) or len(key) < 32:
            return None
        return bytes(key)
