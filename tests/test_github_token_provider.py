from pawn_storage import CallbackGitHubTokenProvider, ContentsTransportError, GitHubContentsHTTPTransport


URL = "https://api.github.com/repos/example/assets/contents/registry/state.json?ref=main"


class FakeResponse:
    def read(self):
        return b'{"ok":true}'


class FakeOpener:
    def __init__(self):
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        return FakeResponse()


def test_callback_provider_fetches_a_fresh_token_for_every_request():
    tokens = iter(("token-one", "token-two"))
    calls = []
    provider = CallbackGitHubTokenProvider(
        lambda: calls.append("lookup") or next(tokens)
    )

    assert provider.get_token() == "token-one"
    assert provider.get_token() == "token-two"
    assert calls == ["lookup", "lookup"]


def test_callback_provider_fails_closed_for_unavailable_or_invalid_secret():
    assert CallbackGitHubTokenProvider(lambda: None).get_token() is None
    assert CallbackGitHubTokenProvider(lambda: "  ").get_token() is None
    assert CallbackGitHubTokenProvider(lambda: "bad\\ntoken").get_token() is None

    def unavailable():
        raise RuntimeError("secret store unavailable")

    assert CallbackGitHubTokenProvider(unavailable).get_token() is None


def test_transport_uses_callback_provider_and_stops_when_secret_lookup_fails():
    opener = FakeOpener()
    tokens = iter(("first-token", None))
    provider = CallbackGitHubTokenProvider(lambda: next(tokens))
    transport = GitHubContentsHTTPTransport(provider, opener=opener)

    assert transport.request("GET", URL) == {"ok": True}
    request, _ = opener.calls[0]
    assert request.get_header("Authorization") == "Bearer first-token"

    try:
        transport.request("GET", URL)
    except ContentsTransportError as exc:
        assert "invalid token" in str(exc)
    else:
        raise AssertionError("missing runtime token must fail closed")

    assert len(opener.calls) == 1
