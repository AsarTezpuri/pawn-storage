import base64
import hashlib
from urllib.parse import unquote, urlsplit

import pytest

import pawn_storage.binary_store as binary_store_module

from pawn_storage.binary_store import (
    BinaryObjectAlreadyExistsError,
    BinaryObjectConflictError,
    BinaryObjectPermissionError,
    BinaryObjectRemoteError,
    BinaryObjectStillPresentError,
    GitHubContentsBinaryObjectStore,
)
from pawn_storage.persistence import ContentsHTTPError


def git_blob_sha(content):
    header = f"blob {len(content)}\\0".encode()
    return hashlib.sha1(header + content).hexdigest()


class ScriptedGitHubTransport:
    """HTTP-contract simulator; no network and no credentials."""
    def __init__(self):
        self.objects = {}
        self.fail_after_put = False
        self.fail_repository_access = None
        self.omit_request_id = False

    def request(self, method, url, *, json=None):
        parts = urlsplit(url)
        if parts.path == "/repos/codistic-pawn/TS-assets":
            if self.fail_repository_access is not None:
                raise ContentsHTTPError(self.fail_repository_access)
            return {"full_name": "codistic-pawn/TS-assets"}
        if "/git/blobs/" in parts.path:
            blob_sha = parts.path.rsplit("/", 1)[-1]
            for content in self.objects.values():
                if git_blob_sha(content) == blob_sha:
                    return {
                        "encoding": "base64",
                        "content": base64.b64encode(content).decode("ascii"),
                    }
            raise ContentsHTTPError(404)

        path = unquote(parts.path.split("/contents/", 1)[1])
        if method == "GET":
            if path not in self.objects:
                raise ContentsHTTPError(404, request_id=None if self.omit_request_id else "gh-request-404")
            content = self.objects[path]
            return {"sha": git_blob_sha(content), "size": len(content)}
        if method == "PUT":
            if path in self.objects:
                raise ContentsHTTPError(422)
            self.objects[path] = base64.b64decode(json["content"])
            if self.fail_after_put:
                self.fail_after_put = False
                raise TimeoutError("response lost after commit")
            return {"content": {"sha": git_blob_sha(self.objects[path])}}
        if method == "DELETE":
            if path not in self.objects:
                raise ContentsHTTPError(404)
            if json["sha"] != git_blob_sha(self.objects[path]):
                raise ContentsHTTPError(409)
            del self.objects[path]
            return {"commit": {"sha": "commit-deleted"}}
        raise AssertionError(f"unexpected request: {method} {url}")


def make_store():
    transport = ScriptedGitHubTransport()
    store = GitHubContentsBinaryObjectStore(
        owner="codistic-pawn", repository="TS-assets",
        branch="main", transport=transport,
    )
    return store, transport


def test_create_reads_back_and_verifies_exact_binary_bytes():
    store, transport = make_store()
    payload = b"\\x00binary\\xffpayload"
    evidence = store.create("assets/example.bin", payload, message="upload test object")
    assert evidence.size_bytes == len(payload)
    assert evidence.sha256 == hashlib.sha256(payload).hexdigest()
    assert store.read("assets/example.bin") == payload
    assert transport.objects["assets/example.bin"] == payload


def test_create_only_refuses_existing_remote_path():
    store, _ = make_store()
    store.create("assets/existing.bin", b"first", message="first")
    with pytest.raises(BinaryObjectAlreadyExistsError):
        store.create("assets/existing.bin", b"second", message="second")
    assert store.read("assets/existing.bin") == b"first"


def test_timeout_after_remote_commit_is_ambiguous_and_inspected_not_reuploaded():
    store, transport = make_store()
    transport.fail_after_put = True
    with pytest.raises(BinaryObjectRemoteError, match="inspect remote state"):
        store.create("assets/ambiguous.bin", b"committed", message="ambiguous upload")
    observed = store.inspect("assets/ambiguous.bin")
    assert observed.sha256 == hashlib.sha256(b"committed").hexdigest()
    with pytest.raises(BinaryObjectAlreadyExistsError):
        store.create("assets/ambiguous.bin", b"committed", message="must not retry blindly")


def test_delete_requires_exact_sha256_and_uses_remote_blob_sha():
    store, transport = make_store()
    evidence = store.create("trash/item.bin", b"original bytes", message="create")
    with pytest.raises(BinaryObjectConflictError, match="refusing deletion"):
        store.delete(
            "trash/item.bin", expected_sha256="0" * 64, message="unsafe delete",
        )
    assert "trash/item.bin" in transport.objects
    deleted = store.delete(
        "trash/item.bin", expected_sha256=evidence.sha256, message="verified delete",
    )
    assert deleted.remote_blob_sha == evidence.remote_blob_sha
    assert "trash/item.bin" not in transport.objects


def test_verify_absent_requires_repository_access_and_exact_object_404():
    from datetime import datetime, timezone
    store, transport = make_store()
    store.create("trash/absent.bin", b"to be removed", message="create")
    evidence = store.delete(
        "trash/absent.bin",
        expected_sha256=hashlib.sha256(b"to be removed").hexdigest(),
        message="delete exact object",
    )
    proof = store.verify_absent(
        "trash/absent.bin", role="original", verified_at=datetime(2026, 12, 29, tzinfo=timezone.utc)
    )
    assert proof.result == "absent_verified"
    assert proof.provider_id == "github:codistic-pawn/TS-assets@main"
    assert proof.path == evidence.path
    assert proof.provider_response_reference == "gh-request-404"
    assert proof.verification_method == "authenticated_repository_access_then_exact_contents_lookup"


def test_404_without_provider_request_reference_is_unknown_not_absent():
    store, transport = make_store()
    transport.omit_request_id = True
    with pytest.raises(BinaryObjectRemoteError, match="absence remains unknown"):
        store.verify_absent("trash/missing.bin", role="original")


def test_repository_permission_error_is_never_treated_as_absence():
    store, transport = make_store()
    transport.fail_repository_access = 403
    with pytest.raises(BinaryObjectPermissionError, match="authenticated access"):
        store.verify_absent("trash/missing.bin", role="original")


def test_existing_object_is_not_reported_absent():
    store, _ = make_store()
    store.create("trash/still-present.bin", b"present", message="create")
    with pytest.raises(BinaryObjectStillPresentError, match="still exists"):
        store.verify_absent("trash/still-present.bin", role="original")


@pytest.mark.parametrize("path", ["../escape", "/absolute", ".git/config", "assets\\\\bad"])
def test_unsafe_paths_are_rejected(path):
    store, _ = make_store()
    with pytest.raises(ValueError, match="safe repository-relative"):
        store.inspect(path)



def test_create_rejects_object_over_provider_limit_before_any_request(monkeypatch):
    monkeypatch.setattr(binary_store_module, "_MAX_OBJECT_BYTES", 3)
    store, transport = make_store()
    calls = []
    original_request = transport.request

    def tracked_request(method, url, *, json=None):
        calls.append((method, url))
        return original_request(method, url, json=json)

    monkeypatch.setattr(transport, "request", tracked_request)

    with pytest.raises(ValueError, match="100 MB Contents API limit"):
        store.create("assets/oversized.bin", b"four", message="reject oversized object")

    assert calls == []
    assert transport.objects == {}
