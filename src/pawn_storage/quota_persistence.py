"""GitHub Contents API persistence for project quota reservation ledgers."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from urllib.parse import quote

from .persistence import ContentsHTTPError, ContentsTransport
from .quota_reservations import QuotaReservationLedger


class QuotaLedgerStoreError(Exception):
    """Base class for quota ledger persistence failures."""


class QuotaLedgerAlreadyExistsError(QuotaLedgerStoreError):
    """Creation was attempted for an existing quota ledger."""


class QuotaLedgerConflictError(QuotaLedgerStoreError):
    """The quota ledger changed since it was read."""


class QuotaLedgerPermissionError(QuotaLedgerStoreError):
    """The authenticated transport lacks repository permission."""


class QuotaLedgerRateLimitError(QuotaLedgerStoreError):
    """GitHub rejected the request due to rate limiting."""


class QuotaLedgerRemoteError(QuotaLedgerStoreError):
    """An unexpected remote or transport failure occurred."""


class QuotaLedgerContentError(QuotaLedgerStoreError):
    """The remote quota ledger content is malformed or unsupported."""


@dataclass(frozen=True, slots=True)
class StoredQuotaReservationLedger:
    ledger: QuotaReservationLedger
    blob_sha: str


class GitHubContentsQuotaReservationStore:
    """Persist one project quota ledger with expected-SHA guarded updates.

    This store is not a distributed lock. Project mutations must be serialized
    by the approved single-writer queue.
    """

    def __init__(
        self, *, owner: str, repository: str, branch: str,
        project_id: str, transport: ContentsTransport,
        path: str = "registry/state/quota-reservations.json",
    ) -> None:
        for name, value in (
            ("owner", owner), ("repository", repository),
            ("branch", branch), ("project_id", project_id),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if (
            not isinstance(path, str) or not path or path.startswith("/")
            or "\\" in path or "\x00" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            raise ValueError("path must be a safe repository-relative POSIX path")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide request(method, url, json=...)")
        self.owner = owner
        self.repository = repository
        self.branch = branch
        self.project_id = project_id
        self.path = path
        self.transport = transport
        self._url = (
            f"https://api.github.com/repos/{quote(owner, safe='')}/"
            f"{quote(repository, safe='')}/contents/{quote(path, safe='/')}"
        )

    def load(self) -> StoredQuotaReservationLedger | None:
        try:
            response = self.transport.request(
                "GET", f"{self._url}?ref={quote(self.branch, safe='')}"
            )
        except ContentsHTTPError as exc:
            if exc.status_code == 404:
                return None
            self._raise_mapped(exc)
        except Exception as exc:
            raise QuotaLedgerRemoteError("quota ledger read failed") from exc
        try:
            encoded, encoding, sha = response["content"], response["encoding"], response["sha"]
            if encoding != "base64" or not isinstance(encoded, str):
                raise ValueError("expected base64 file content")
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing blob SHA")
            raw = base64.b64decode("".join(encoded.split()), validate=True)
            ledger = QuotaReservationLedger.from_json(raw.decode("utf-8"))
            if ledger.project_id != self.project_id:
                raise ValueError("quota ledger belongs to another project")
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise QuotaLedgerContentError("remote quota ledger is invalid") from exc
        return StoredQuotaReservationLedger(ledger=ledger, blob_sha=sha)

    def create(self, ledger: QuotaReservationLedger, *, message: str) -> str:
        return self._write(ledger, message=message, expected_sha=None)

    def update(
        self, ledger: QuotaReservationLedger, *, expected_sha: str, message: str
    ) -> str:
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            raise ValueError("expected_sha is required for updates")
        return self._write(ledger, message=message, expected_sha=expected_sha)

    def _write(
        self, ledger: QuotaReservationLedger, *,
        message: str, expected_sha: str | None,
    ) -> str:
        if not isinstance(ledger, QuotaReservationLedger):
            raise ValueError("ledger must be a QuotaReservationLedger")
        if ledger.project_id != self.project_id:
            raise ValueError("quota ledger belongs to another project")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty commit message")
        payload: dict[str, object] = {
            "message": message,
            "content": base64.b64encode(ledger.to_json().encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if expected_sha is not None:
            payload["sha"] = expected_sha
        try:
            response = self.transport.request("PUT", self._url, json=payload)
        except ContentsHTTPError as exc:
            if expected_sha is None and exc.status_code in {409, 422}:
                raise QuotaLedgerAlreadyExistsError(
                    "quota ledger already exists; load it before updating"
                ) from exc
            self._raise_mapped(exc)
        except Exception as exc:
            raise QuotaLedgerRemoteError("quota ledger write failed") from exc
        try:
            sha = response["content"]["sha"]
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing returned blob SHA")
            return sha
        except (KeyError, TypeError, ValueError) as exc:
            raise QuotaLedgerContentError("GitHub response omitted the new quota ledger blob SHA") from exc

    @staticmethod
    def _raise_mapped(exc: ContentsHTTPError) -> None:
        if exc.status_code in {409, 412}:
            raise QuotaLedgerConflictError("quota ledger changed; reload before updating") from exc
        if exc.status_code in {401, 403}:
            raise QuotaLedgerPermissionError("repository access was denied") from exc
        if exc.status_code == 429:
            raise QuotaLedgerRateLimitError("GitHub rate limit reached") from exc
        raise QuotaLedgerRemoteError(
            f"GitHub Contents API request failed with HTTP {exc.status_code}"
        ) from exc
