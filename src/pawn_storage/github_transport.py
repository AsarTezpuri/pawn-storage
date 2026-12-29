"""Authenticated, fail-closed GitHub Contents API HTTP transport.

Credentials are supplied at runtime through an injected token provider. This
module never reads environment variables, persists tokens, retries writes, or
follows redirects that could forward credentials to another host.
"""
from __future__ import annotations

import json
import ssl
from typing import Callable, Mapping, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
)

from .persistence import ContentsHTTPError


class GitHubTokenProvider(Protocol):
    """Runtime credential source; implementations own secure token provisioning."""

    def get_token(self) -> str:
        """Return a short-lived or otherwise appropriately scoped GitHub token."""
        ...


class ContentsTransportError(RuntimeError):
    """The HTTP transport could not complete a request with a trustworthy result."""


class _RejectRedirects(HTTPRedirectHandler):
    """Never forward an authenticated API request through an HTTP redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubContentsHTTPTransport:
    """Implement the shared ContentsTransport contract using the Python standard library.

    Only HTTPS requests to api.github.com repository endpoints are accepted.
    The injected token provider is called for each request so the host can rotate
    credentials without reconstructing every storage adapter.
    """

    def __init__(
        self,
        token_provider: GitHubTokenProvider | Callable[[], str],
        *,
        timeout: float = 20.0,
        user_agent: str = "pawn-storage/0.1",
        opener=None,
    ) -> None:
        if token_provider is None or not (
            callable(token_provider) or callable(getattr(token_provider, "get_token", None))
        ):
            raise ValueError("token_provider must be callable or provide get_token()")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("timeout must be a positive number of seconds")
        if not isinstance(user_agent, str) or not user_agent.strip() or "\r" in user_agent or "\n" in user_agent:
            raise ValueError("user_agent must be a non-empty single-line string")
        self.token_provider = token_provider
        self.timeout = float(timeout)
        self.user_agent = user_agent
        self.opener = opener or build_opener(_RejectRedirects())

    @staticmethod
    def _validate_url(url: str) -> None:
        if not isinstance(url, str) or not url or "\x00" in url or "\r" in url or "\n" in url:
            raise ValueError("url must be a valid GitHub API URL")
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise ValueError("url must be a valid GitHub API URL") from exc
        decoded_path = unquote(parsed.path)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "api.github.com"
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.fragment
            or not decoded_path.startswith("/repos/")
            or "\\" in decoded_path
            or any(part in {"", ".", ".."} for part in decoded_path.split("/")[1:])
        ):
            raise ValueError("only safe HTTPS api.github.com repository endpoints are allowed")

    def _token(self) -> str:
        try:
            provider = self.token_provider
            token = provider() if callable(provider) else provider.get_token()
        except Exception as exc:
            raise ContentsTransportError("GitHub credential provider failed") from exc
        if not isinstance(token, str) or not token.strip() or any(ch in token for ch in "\r\n"):
            raise ContentsTransportError("GitHub credential provider returned an invalid token")
        return token.strip()

    def request(
        self,
        method: str,
        url: str,
        *,
        json: Mapping[str, object] | None = None,
    ) -> Mapping[str, object]:
        """Perform one request; callers must reconcile ambiguous writes, never auto-retry."""
        if not isinstance(method, str) or method.upper() not in {"GET", "PUT", "DELETE"}:
            raise ValueError("method must be GET, PUT, or DELETE")
        method = method.upper()
        self._validate_url(url)
        if json is not None and not isinstance(json, Mapping):
            raise ValueError("json payload must be a mapping or None")
        if method == "GET" and json is not None:
            raise ValueError("GET requests must not include a JSON body")

        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token()}",
            "User-Agent": self.user_agent,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        body = None
        if json is not None:
            headers["Content-Type"] = "application/json"
            try:
                body = __import__("json").dumps(
                    dict(json), ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise ValueError("JSON payload must contain JSON-serializable values") from exc

        request = Request(url, data=body, headers=headers, method=method)
        try:
            response = self.opener.open(request, timeout=self.timeout)
            raw = response.read()
        except HTTPError as exc:
            request_id = exc.headers.get("X-GitHub-Request-Id") if exc.headers else None
            raise ContentsHTTPError(
                exc.code,
                "GitHub Contents API request failed",
                request_id=request_id,
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ContentsTransportError(
                "GitHub transport failed; a write outcome may be unknown and must be inspected"
            ) from exc
        except Exception as exc:
            raise ContentsTransportError("GitHub transport failed") from exc

        if not raw:
            return {}
        try:
            decoded = json_module_loads(raw)
        except (UnicodeDecodeError, ValueError, TypeError) as exc:
            raise ContentsTransportError("GitHub returned a non-JSON response") from exc
        if not isinstance(decoded, Mapping):
            raise ContentsTransportError("GitHub returned a JSON response that is not an object")
        return decoded


def json_module_loads(raw: bytes):
    """Decode one UTF-8 JSON response without exposing response data in errors."""
    return json.loads(raw.decode("utf-8"))
