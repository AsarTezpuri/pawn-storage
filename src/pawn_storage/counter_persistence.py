"""GitHub Contents API persistence for Asset ID counter states."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from urllib.parse import quote

from .counters import AssetIdCounterScope, AssetIdCounterState
from .persistence import ContentsHTTPError, ContentsTransport


class CounterStoreError(Exception):
    """Base class for counter-state persistence failures."""


class CounterAlreadyExistsError(CounterStoreError):
    """Creation was attempted for an existing counter state."""


class CounterConflictError(CounterStoreError):
    """The counter state changed since it was read."""


class CounterPermissionError(CounterStoreError):
    """The authenticated transport lacks repository permission."""


class CounterRateLimitError(CounterStoreError):
    """GitHub rejected the request due to rate limiting."""


class CounterRemoteError(CounterStoreError):
    """An unexpected remote or transport failure occurred."""


class CounterContentError(CounterStoreError):
    """The remote counter-state content is malformed or unsupported."""


@dataclass(frozen=True, slots=True)
class StoredAssetIdCounterState:
    state: AssetIdCounterState
    blob_sha: str


COUNTER_STATE_ROOT = "registry/state/counters"


def counter_state_path(scope: AssetIdCounterScope) -> str:
    """Return the documented date-partitioned path for one counter scope."""
    if not isinstance(scope, AssetIdCounterScope):
        raise ValueError("scope must be an AssetIdCounterScope")
    day_key = scope.upload_date_local.strftime("%Y%m%d")
    return (
        f"{COUNTER_STATE_ROOT}/{scope.story_code}/"
        f"{scope.purpose_code}-{scope.file_type_code}-{day_key}.json"
    )


class GitHubContentsAssetIdCounterStore:
    """Persist one counter state per scope using SHA-guarded Contents updates.

    This store is not a distributed lock. Callers must serialize mutations
    through the approved single-writer queue for the project.
    """

    def __init__(
        self, *, owner: str, repository: str, branch: str,
        project_id: str, project_code: str, transport: ContentsTransport,
    ) -> None:
        for name, value in (
            ("owner", owner), ("repository", repository), ("branch", branch),
            ("project_id", project_id), ("project_code", project_code),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide request(method, url, json=...)")
        self.owner = owner
        self.repository = repository
        self.branch = branch
        self.project_id = project_id
        self.project_code = project_code
        self.path_root = COUNTER_STATE_ROOT
        self.transport = transport

    def _url(self, scope: AssetIdCounterScope) -> str:
        self._validate_scope(scope)
        path = counter_state_path(scope)
        return (
            f"https://api.github.com/repos/{quote(self.owner, safe='')}/"
            f"{quote(self.repository, safe='')}/contents/{quote(path, safe='/')}"
        )

    def _validate_scope(self, scope: AssetIdCounterScope) -> None:
        if not isinstance(scope, AssetIdCounterScope):
            raise ValueError("scope must be an AssetIdCounterScope")
        if scope.project_id != self.project_id or scope.project_code != self.project_code:
            raise ValueError("counter scope does not belong to the configured project")

    def load(self, scope: AssetIdCounterScope) -> StoredAssetIdCounterState | None:
        """Load and strictly validate one counter state; return None if absent."""
        url = self._url(scope)
        try:
            response = self.transport.request(
                "GET", f"{url}?ref={quote(self.branch, safe='')}"
            )
        except ContentsHTTPError as exc:
            if exc.status_code == 404:
                return None
            self._raise_mapped(exc)
        except Exception as exc:
            raise CounterRemoteError("counter state read failed") from exc
        try:
            encoded, encoding, sha = response["content"], response["encoding"], response["sha"]
            if encoding != "base64" or not isinstance(encoded, str):
                raise ValueError("expected base64 file content")
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing blob SHA")
            raw = base64.b64decode("".join(encoded.split()), validate=True)
            state = AssetIdCounterState.from_json(raw.decode("utf-8"))
            self._validate_scope(state.scope)
            if state.scope != scope:
                raise ValueError("stored counter scope does not match requested scope")
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise CounterContentError("remote counter state is invalid") from exc
        return StoredAssetIdCounterState(state=state, blob_sha=sha)

    def create(self, state: AssetIdCounterState, *, message: str) -> str:
        """Create a counter state without overwriting an existing document."""
        return self._write(state, message=message, expected_sha=None)

    def update(
        self, state: AssetIdCounterState, *, expected_sha: str, message: str
    ) -> str:
        """Update only when expected_sha still matches the remote blob."""
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            raise ValueError("expected_sha is required for updates")
        return self._write(state, message=message, expected_sha=expected_sha)

    def _write(
        self, state: AssetIdCounterState, *, message: str, expected_sha: str | None
    ) -> str:
        if not isinstance(state, AssetIdCounterState):
            raise ValueError("state must be an AssetIdCounterState")
        self._validate_scope(state.scope)
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty commit message")
        url = self._url(state.scope)
        payload: dict[str, object] = {
            "message": message,
            "content": base64.b64encode(state.to_json().encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if expected_sha is not None:
            payload["sha"] = expected_sha
        try:
            response = self.transport.request("PUT", url, json=payload)
        except ContentsHTTPError as exc:
            if expected_sha is None and exc.status_code in {409, 422}:
                raise CounterAlreadyExistsError(
                    "counter state already exists; load it before updating"
                ) from exc
            self._raise_mapped(exc)
        except Exception as exc:
            raise CounterRemoteError("counter state write failed") from exc
        try:
            sha = response["content"]["sha"]
            if not isinstance(sha, str) or not sha:
                raise ValueError("missing returned blob SHA")
            return sha
        except (KeyError, TypeError, ValueError) as exc:
            raise CounterContentError("GitHub response omitted the new counter blob SHA") from exc

    @staticmethod
    def _raise_mapped(exc: ContentsHTTPError) -> None:
        if exc.status_code in {409, 412}:
            raise CounterConflictError("counter state changed; reload and reconcile") from exc
        if exc.status_code in {401, 403}:
            raise CounterPermissionError("repository access was denied") from exc
        if exc.status_code == 429:
            raise CounterRateLimitError("GitHub rate limit reached") from exc
        raise CounterRemoteError(
            f"GitHub Contents API request failed with HTTP {exc.status_code}"
        ) from exc
