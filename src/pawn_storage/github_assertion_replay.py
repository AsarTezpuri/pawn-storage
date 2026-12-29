"""Durable, create-only replay claims backed by the GitHub Contents API."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import quote

from .host_auth_hmac import HostAssertionReplayGuard
from .persistence import ContentsHTTPError, ContentsTransport


class GitHubContentsHostAssertionReplayGuard:
    """Claim assertion IDs with immutable create-only files in a pinned repository.

    A duplicate or ambiguous create is rejected. This intentionally prefers a
    false-negative authentication over accepting an assertion whose claim may
    already have been consumed. The repository and branch must be deployment-
    pinned and writable only by the trusted host.
    """

    def __init__(
        self,
        *,
        owner: str,
        repository: str,
        branch: str,
        transport: ContentsTransport,
        root: str = "auth/replay",
    ) -> None:
        for name, value in (("owner", owner), ("repository", repository), ("branch", branch), ("root", root)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if (
            root.startswith("/")
            or "\\" in root
            or "\x00" in root
            or any(part in {"", ".", ".."} for part in root.split("/"))
        ):
            raise ValueError("root must be a safe repository-relative POSIX path")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide request(method, url, json=...)")
        self.owner, self.repository, self.branch = owner, repository, branch
        self.transport, self.root = transport, root

    def claim_path(self, assertion_id: str) -> str:
        if not isinstance(assertion_id, str) or not assertion_id.strip() or len(assertion_id) > 1024:
            raise ValueError("assertion_id must be a non-empty string of at most 1024 characters")
        digest = hashlib.sha256(assertion_id.encode("utf-8")).hexdigest()
        return f"{self.root}/{digest[:2]}/{digest}.json"

    def claim_once(self, assertion_id: str, expires_at: datetime) -> bool:
        """Atomically create a replay marker; return False when already claimed."""
        if not isinstance(expires_at, datetime) or expires_at.tzinfo is None or expires_at.utcoffset() is None:
            raise ValueError("expires_at must be timezone-aware")
        path = self.claim_path(assertion_id)
        document = {
            "schema_version": 1,
            "assertion_id": assertion_id,
            "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
        }
        url = (
            f"https://api.github.com/repos/{quote(self.owner, safe='')}/"
            f"{quote(self.repository, safe='')}/contents/{quote(path, safe='/')}"
        )
        payload = {
            "message": "Claim trusted-host actor assertion replay ID",
            "content": base64.b64encode(
                json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).decode("ascii"),
            "branch": self.branch,
        }
        try:
            response = self.transport.request("PUT", url, json=payload)
        except ContentsHTTPError as exc:
            if exc.status_code in {409, 422}:
                return False
            raise
        # Missing acknowledgement is not success: never retry or infer a claim.
        try:
            sha = response["content"]["sha"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError("replay claim response omitted its created blob SHA") from exc
        if not isinstance(sha, str) or not sha:
            raise RuntimeError("replay claim response omitted its created blob SHA")
        return True
