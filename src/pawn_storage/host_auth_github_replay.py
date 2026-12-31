"""GitHub Contents API-backed, create-once assertion replay guard.

Each assertion ID maps to one immutable marker file. A create-only Contents
write (no prior SHA) is the atomic claim: exactly one concurrent verifier can
create the marker. Existing markers reject replay. Marker retention/cleanup is
an operational policy; expired markers may be removed only after the signed
assertion's expiry plus the configured clock-skew/retention window.
"""
from __future__ import annotations

import base64
from datetime import datetime
import hashlib
import json
from urllib.parse import quote

from .persistence import ContentsHTTPError, ContentsTransport


class GitHubContentsAssertionReplayGuard:
    """Durably claim assertion IDs using create-only GitHub Contents writes."""

    def __init__(
        self, *, owner: str, repository: str, branch: str, root: str,
        transport: ContentsTransport,
    ) -> None:
        for name, value in (("owner", owner), ("repository", repository), ("branch", branch)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if (
            not isinstance(root, str) or not root.strip() or root.startswith("/")
            or "\\" in root or "\x00" in root
            or any(part in {"", ".", ".."} for part in root.split("/"))
        ):
            raise ValueError("root must be a safe repository-relative POSIX path")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide request()")
        self.owner, self.repository, self.branch = owner, repository, branch
        self.root, self.transport = root, transport

    def claim_once(self, assertion_id: str, expires_at: datetime) -> bool:
        """Return True only when this call durably creates the unique marker."""
        if not isinstance(assertion_id, str) or not assertion_id.strip() or "\x00" in assertion_id:
            return False
        if not isinstance(expires_at, datetime) or expires_at.tzinfo is None or expires_at.utcoffset() is None:
            return False
        digest = hashlib.sha256(assertion_id.encode("utf-8")).hexdigest()
        path = f"{self.root}/{digest[:2]}/{digest}.json"
        url = (
            f"https://api.github.com/repos/{quote(self.owner, safe='')}/"
            f"{quote(self.repository, safe='')}/contents/{quote(path, safe='/')}"
        )
        document = json.dumps(
            {"assertion_id_sha256": digest, "expires_at": expires_at.isoformat()},
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        payload = {
            "message": f"Claim host assertion replay marker {digest[:16]}",
            "content": base64.b64encode(document).decode("ascii"),
            "branch": self.branch,
        }
        try:
            response = self.transport.request("PUT", url, json=payload)
        except ContentsHTTPError as exc:
            if exc.status_code in {409, 422}:
                return False
            raise
        # A success response must prove that GitHub created the content object.
        try:
            sha = response["content"]["sha"]
        except (KeyError, TypeError):
            return False
        return isinstance(sha, str) and bool(sha.strip())
