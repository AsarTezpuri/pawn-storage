import base64
from datetime import datetime, timezone
import hashlib
from urllib.parse import unquote, urlsplit

import pytest

from pawn_storage.binary_store import (
    BinaryObjectNotFoundError, BinaryObjectRemoteError,
    BinaryObjectStillPresentError, GitHubContentsBinaryObjectStore,
)
from pawn_storage.lifecycle_objects import LifecycleObjectExecutionError, LifecycleObjectExecutor
from pawn_storage.persistence import ContentsHTTPError


def git_blob_sha(content):
    header = f"blob {len(content)}\\0".encode()
    return hashlib.sha1(header + content).hexdigest()


class ScriptedGitHubTransport:
    def __init__(self):
        self.objects = {}
        self.fail_after_put_once = False
        self.fail_before_put_once = False
        self.fail_after_delete_once = False
        self.fail_before_delete_once = False
        self.fail_get_once = False
        self.fail_get_after_put_once = False
        self.fail_get_after_delete_once = False

    def request(self, method, url, *, json=None):
        parts = urlsplit(url)
        if parts.path == "/repos/codistic-pawn/TS-assets":
            return {"full_name": "codistic-pawn/TS-assets"}
        if "/git/blobs/" in parts.path:
            sha = parts.path.rsplit("/", 1)[-1]
            for content in self.objects.values():
                if git_blob_sha(content) == sha:
                    return {"encoding": "base64", "content": base64.b64encode(content).decode("ascii")}
            raise ContentsHTTPError(404, request_id="blob-missing")
        path = unquote(parts.path.split("/contents/", 1)[1])
        if method == "GET":
            if self.fail_get_once:
                self.fail_get_once = False
                raise TimeoutError("simulated provider read-back outage")
            if path not in self.objects:
                raise ContentsHTTPError(404, request_id="gh-request-404")
            content = self.objects[path]
            return {"sha": git_blob_sha(content), "size": len(content)}
        if method == "PUT":
            if path in self.objects:
                raise ContentsHTTPError(422)
            if self.fail_before_put_once:
                self.fail_before_put_once = False
                raise TimeoutError("simulated lost PUT before provider commit")
            self.objects[path] = base64.b64decode(json["content"])
            if self.fail_after_put_once:
                self.fail_after_put_once = False
                if self.fail_get_after_put_once:
                    self.fail_get_after_put_once = False
                    self.fail_get_once = True
                raise TimeoutError("simulated lost acknowledgement after provider commit")
            return {"content": {"sha": git_blob_sha(self.objects[path])}}
        if method == "DELETE":
            if path not in self.objects:
                raise ContentsHTTPError(404, request_id="gh-request-404")
            if json["sha"] != git_blob_sha(self.objects[path]):
                raise ContentsHTTPError(409)
            if self.fail_before_delete_once:
                self.fail_before_delete_once = False
                raise TimeoutError("simulated lost delete request before provider commit")
            del self.objects[path]
            if self.fail_after_delete_once:
                self.fail_after_delete_once = False
                if self.fail_get_after_delete_once:
                    self.fail_get_after_delete_once = False
                    self.fail_get_once = True
                raise TimeoutError("simulated lost delete acknowledgement after provider commit")
            return {"commit": {"sha": "commit-deleted"}}
        raise AssertionError(f"unexpected request: {method} {url}")


def make_store():
    transport = ScriptedGitHubTransport()
    store = GitHubContentsBinaryObjectStore(
        owner="codistic-pawn", repository="TS-assets",
        branch="main", transport=transport,
    )
    return store, transport


NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)


def test_move_copies_verifies_and_removes_source():
    store, _ = make_store()
    payload = b"lifecycle-original-bytes"
    digest = hashlib.sha256(payload).hexdigest()
    store.create("assets/source.webp", payload, message="upload")
    executor = LifecycleObjectExecutor(store)

    evidence = executor.move(
        role="original", source_path="assets/source.webp",
        destination_path="trash/assets/source.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )

    assert evidence.result == "present_verified"
    assert evidence.object_path == "trash/assets/source.webp"
    assert store.read("trash/assets/source.webp") == payload
    with pytest.raises(BinaryObjectNotFoundError):
        store.inspect("assets/source.webp")


def test_move_create_timeout_before_provider_commit_preserves_source_and_fails_closed():
    store, transport = make_store()
    payload = b"destination-create-not-committed"
    digest = hashlib.sha256(payload).hexdigest()
    store.create("assets/source.webp", payload, message="upload")
    transport.fail_before_put_once = True
    executor = LifecycleObjectExecutor(store)

    with pytest.raises(BinaryObjectRemoteError, match="outcome may be unknown"):
        executor.move(
            role="original", source_path="assets/source.webp",
            destination_path="trash/assets/source.webp",
            expected_size=len(payload), expected_sha256=digest,
            operation_id="lifecycle-op-0001", at=NOW,
        )

    assert store.read("assets/source.webp") == payload
    with pytest.raises(BinaryObjectNotFoundError):
        store.inspect("trash/assets/source.webp")
    assert list(transport.objects) == ["assets/source.webp"]


def test_move_recovers_destination_create_acknowledgement_loss_from_exact_readback():
    store, transport = make_store()
    payload = b"recover-destination-create-ack-loss"
    digest = hashlib.sha256(payload).hexdigest()
    store.create("assets/source.webp", payload, message="upload")
    transport.fail_after_put_once = True
    executor = LifecycleObjectExecutor(store)

    evidence = executor.move(
        role="original", source_path="assets/source.webp",
        destination_path="trash/assets/source.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )

    assert evidence.result == "present_verified"
    assert store.read("trash/assets/source.webp") == payload
    with pytest.raises(BinaryObjectNotFoundError):
        store.inspect("assets/source.webp")
    assert list(transport.objects) == ["trash/assets/source.webp"]


def test_move_replay_reconciles_existing_destination_and_absent_source():
    store, _ = make_store()
    payload = b"retry-safe-bytes"
    digest = hashlib.sha256(payload).hexdigest()
    store.create("assets/source.webp", payload, message="upload")
    executor = LifecycleObjectExecutor(store)
    executor.move(
        role="original", source_path="assets/source.webp",
        destination_path="trash/assets/source.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )
    replay = executor.move(
        role="original", source_path="assets/source.webp",
        destination_path="trash/assets/source.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )
    assert replay.result == "present_verified"


def test_move_rejects_conflicting_destination_bytes():
    store, _ = make_store()
    payload = b"source"
    store.create("assets/source.webp", payload, message="upload")
    store.create("trash/assets/source.webp", b"different", message="other")
    executor = LifecycleObjectExecutor(store)
    with pytest.raises(LifecycleObjectExecutionError, match="does not match"):
        executor.move(
            role="original", source_path="assets/source.webp",
            destination_path="trash/assets/source.webp",
            expected_size=len(payload), expected_sha256=hashlib.sha256(payload).hexdigest(),
            operation_id="lifecycle-op-0001", at=NOW,
        )


def test_move_rejects_when_source_and_destination_are_both_missing():
    store, _ = make_store()
    executor = LifecycleObjectExecutor(store)
    with pytest.raises(LifecycleObjectExecutionError, match="neither source nor destination"):
        executor.move(
            role="original", source_path="assets/missing.webp",
            destination_path="trash/assets/missing.webp",
            expected_size=10, expected_sha256="a" * 64,
            operation_id="lifecycle-op-0001", at=NOW,
        )


def test_delete_recovers_acknowledgement_loss_from_exact_absence_proof():
    store, transport = make_store()
    payload = b"delete-ack-loss-after-commit"
    digest = hashlib.sha256(payload).hexdigest()
    path = "assets/delete-after-commit.webp"
    store.create(path, payload, message="upload")
    transport.fail_after_delete_once = True
    executor = LifecycleObjectExecutor(store)

    evidence, absence = executor.delete(
        role="original", path=path, expected_size=len(payload),
        expected_sha256=digest, operation_id="lifecycle-op-0001", at=NOW,
    )

    assert evidence.result == "absent_verified"
    assert absence.result == "absent_verified"
    assert absence.path == path
    with pytest.raises(BinaryObjectNotFoundError):
        store.inspect(path)


def test_delete_acknowledgement_loss_before_commit_fails_closed_when_object_remains():
    store, transport = make_store()
    payload = b"delete-not-committed"
    digest = hashlib.sha256(payload).hexdigest()
    path = "assets/delete-before-commit.webp"
    store.create(path, payload, message="upload")
    transport.fail_before_delete_once = True
    executor = LifecycleObjectExecutor(store)

    with pytest.raises(BinaryObjectStillPresentError):
        executor.delete(
            role="original", path=path, expected_size=len(payload),
            expected_sha256=digest, operation_id="lifecycle-op-0001", at=NOW,
        )

    assert store.read(path) == payload


def test_delete_returns_typed_role_bound_absence_proof():
    store, _ = make_store()
    payload = b"delete-me"
    digest = hashlib.sha256(payload).hexdigest()
    store.create("trash/assets/delete.webp", payload, message="upload")
    executor = LifecycleObjectExecutor(store)
    evidence, absence = executor.delete(
        role="preview", path="trash/assets/delete.webp",
        expected_size=len(payload), expected_sha256=digest,
        operation_id="lifecycle-op-0001", at=NOW,
    )
    assert evidence.result == "absent_verified"
    assert evidence.role == "preview"
    assert absence.role == "preview"
    assert absence.path == "trash/assets/delete.webp"



def test_move_fails_closed_when_destination_readback_is_unavailable_after_commit():
    store, transport = make_store()
    payload = b"destination-committed-but-readback-unavailable"
    digest = hashlib.sha256(payload).hexdigest()
    source = "assets/source.webp"
    destination = "trash/assets/source.webp"
    store.create(source, payload, message="upload")
    transport.fail_after_put_once = True
    transport.fail_get_after_put_once = True
    executor = LifecycleObjectExecutor(store)

    with pytest.raises(BinaryObjectRemoteError):
        executor.move(
            role="original", source_path=source, destination_path=destination,
            expected_size=len(payload), expected_sha256=digest,
            operation_id="lifecycle-op-0001", at=NOW,
        )

    assert store.read(source) == payload
    assert store.read(destination) == payload


def test_delete_fails_closed_when_absence_readback_is_unavailable_after_commit():
    store, transport = make_store()
    payload = b"delete-committed-but-absence-readback-unavailable"
    digest = hashlib.sha256(payload).hexdigest()
    path = "assets/delete-readback-outage.webp"
    store.create(path, payload, message="upload")
    transport.fail_after_delete_once = True
    transport.fail_get_after_delete_once = True
    executor = LifecycleObjectExecutor(store)

    with pytest.raises(BinaryObjectRemoteError):
        executor.delete(
            role="original", path=path, expected_size=len(payload),
            expected_sha256=digest, operation_id="lifecycle-op-0001", at=NOW,
        )

    with pytest.raises(BinaryObjectNotFoundError):
        store.inspect(path)
