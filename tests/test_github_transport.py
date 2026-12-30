from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from pawn_storage.github_transport import (
    ContentsTransportError,
    GitHubContentsHTTPTransport,
    _RejectRedirects,
)
from pawn_storage.persistence import ContentsHTTPError


URL = "https://api.github.com/repos/example/assets/contents/registry/state.json?ref=main"


class FakeResponse:
    def __init__(self, value):
        self.value = value

    def read(self):
        return self.value


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response = response if response is not None else b'{"ok":true}'
        self.error = error
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        if self.error is not None:
            raise self.error
        return FakeResponse(self.response)


def test_get_uses_injected_token_and_returns_json_object():
    opener = FakeOpener(b'{"name":"assets","private":true}')
    calls = []
    transport = GitHubContentsHTTPTransport(
        lambda: calls.append("token-requested") or "runtime-secret",
        opener=opener,
    )

    result = transport.request("GET", URL)

    request, timeout = opener.calls[0]
    assert result == {"name": "assets", "private": True}
    assert calls == ["token-requested"]
    assert request.get_header("Authorization") == "Bearer runtime-secret"
    assert request.get_header("Accept") == "application/vnd.github+json"
    assert request.get_header("X-github-api-version") == "2022-11-28"
    assert request.get_method() == "GET"
    assert request.data is None
    assert timeout == 20.0


def test_put_serializes_json_and_requests_a_fresh_token_each_time():
    opener = FakeOpener(b'{"content":{"sha":"blob-1"}}')
    tokens = iter(("token-one", "token-two"))
    transport = GitHubContentsHTTPTransport(lambda: next(tokens), opener=opener)

    first = transport.request("PUT", URL, json={"message": "create", "content": "YQ=="})
    second = transport.request("DELETE", URL, json={"message": "delete", "sha": "blob-1"})

    assert first == {"content": {"sha": "blob-1"}}
    assert second == {"content": {"sha": "blob-1"}}
    first_request, _ = opener.calls[0]
    second_request, _ = opener.calls[1]
    assert first_request.get_header("Authorization") == "Bearer token-one"
    assert second_request.get_header("Authorization") == "Bearer token-two"
    assert first_request.get_method() == "PUT"
    assert first_request.data == b'{"message":"create","content":"YQ=="}'
    assert second_request.get_method() == "DELETE"


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com/repos/example/assets/contents/a",
        "https://github.com/example/assets",
        "https://attacker.example/repos/example/assets",
        "https://user:pass@api.github.com/repos/example/assets",
        "https://api.github.com:444/repos/example/assets",
        "https://api.github.com/repos/example/assets/contents/%2e%2e/secrets",
        "https://api.github.com/repos/example/assets/contents/a#fragment",
        "https://api.github.com/users/example",
    ],
)
def test_rejects_unsafe_or_non_repository_urls_before_request(url):
    opener = FakeOpener()
    transport = GitHubContentsHTTPTransport(lambda: "token", opener=opener)

    with pytest.raises(ValueError):
        transport.request("GET", url)

    assert opener.calls == []


def test_rejects_unsupported_methods_and_get_bodies():
    transport = GitHubContentsHTTPTransport(lambda: "token", opener=FakeOpener())

    with pytest.raises(ValueError, match="GET, PUT, or DELETE"):
        transport.request("PATCH", URL)
    with pytest.raises(ValueError, match="GET requests"):
        transport.request("GET", URL, json={"x": 1})


def test_maps_http_errors_without_exposing_response_body_and_preserves_request_id():
    headers = Message()
    headers["X-GitHub-Request-Id"] = "request-123"
    error = HTTPError(URL, 403, "forbidden", headers, BytesIO(b"private response body"))
    transport = GitHubContentsHTTPTransport(lambda: "token", opener=FakeOpener(error=error))

    with pytest.raises(ContentsHTTPError) as raised:
        transport.request("PUT", URL, json={"message": "write"})

    assert raised.value.status_code == 403
    assert raised.value.request_id == "request-123"
    assert "private response body" not in str(raised.value)


def test_network_timeout_is_ambiguous_and_is_not_retried():
    opener = FakeOpener(error=URLError("connection timed out"))
    transport = GitHubContentsHTTPTransport(lambda: "token", opener=opener)

    with pytest.raises(ContentsTransportError, match="outcome may be unknown"):
        transport.request("PUT", URL, json={"message": "write"})

    assert len(opener.calls) == 1


def test_invalid_credentials_fail_closed_without_sending_request():
    opener = FakeOpener()
    transport = GitHubContentsHTTPTransport(lambda: "bad\ntoken", opener=opener)

    with pytest.raises(ContentsTransportError, match="invalid token"):
        transport.request("GET", URL)

    assert opener.calls == []


@pytest.mark.parametrize("body", [b"not-json", b'["not","an","object"]'])
def test_rejects_non_json_and_non_object_responses(body):
    transport = GitHubContentsHTTPTransport(lambda: "token", opener=FakeOpener(body))

    with pytest.raises(ContentsTransportError):
        transport.request("GET", URL)


def test_empty_success_response_returns_empty_mapping():
    transport = GitHubContentsHTTPTransport(lambda: "token", opener=FakeOpener(b""))

    assert transport.request("DELETE", URL) == {}



def test_default_transport_installs_redirect_rejection_handler():
    transport = GitHubContentsHTTPTransport(lambda: "runtime-secret")
    assert any(isinstance(handler, _RejectRedirects) for handler in transport.opener.handlers)

    request = Request(URL)
    redirected = _RejectRedirects().redirect_request(
        request, None, 302, "Found",
        {"Location": "https://attacker.invalid/collect"},
        "https://attacker.invalid/collect",
    )
    assert redirected is None
