"""Deterministic fake binary store contract tests; no network or production writes."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True)
class ObjectEvidence:
    path: str
    size_bytes: int
    sha256: str


class AlreadyExistsError(Exception):
    pass


class FakeBinaryObjectStore:
    """In-memory create-only store with injectable timeout-after-commit behavior."""

    def __init__(self):
        self._objects: dict[str, bytes] = {}
        self.fail_after_create = False
        self.delete_calls = 0

    @staticmethod
    def _validate_path(path: str) -> None:
        if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
            raise ValueError("path must be a canonical repository-relative POSIX path")
        parts = path.split("/")
        if any(part in {"", ".", ".."} for part in parts) or parts[0].lower() == ".git":
            raise ValueError("path contains an unsafe component")

    def create(self, path: str, content: bytes) -> ObjectEvidence:
        self._validate_path(path)
        if not isinstance(content, bytes):
            raise TypeError("content must be bytes")
        if path in self._objects:
            raise AlreadyExistsError(path)
        self._objects[path] = content
        if self.fail_after_create:
            self.fail_after_create = False
            raise TimeoutError("simulated timeout after remote commit")
        return self.inspect(path)

    def inspect(self, path: str) -> ObjectEvidence:
        self._validate_path(path)
        if path not in self._objects:
            raise FileNotFoundError(path)
        content = self._objects[path]
        return ObjectEvidence(path, len(content), hashlib.sha256(content).hexdigest())

    def read(self, path: str) -> bytes:
        self._validate_path(path)
        try:
            return self._objects[path]
        except KeyError as exc:
            raise FileNotFoundError(path) from exc

    def delete(self, path: str, *, expected_sha256: str) -> ObjectEvidence:
        self._validate_path(path)
        current = self.inspect(path)
        if current.sha256 != expected_sha256:
            raise ValueError("object identity changed; refusing deletion")
        self.delete_calls += 1
        del self._objects[path]
        return current


def test_create_only_refuses_overwrite_and_reports_verified_hash():
    store = FakeBinaryObjectStore()
    content = b"talesmith-test-payload"
    evidence = store.create("assets/test.bin", content)
    assert evidence.size_bytes == len(content)
    assert evidence.sha256 == hashlib.sha256(content).hexdigest()
    try:
        store.create("assets/test.bin", b"replacement")
    except AlreadyExistsError:
        pass
    else:
        raise AssertionError("create-only store overwrote an existing object")
    assert store.read("assets/test.bin") == content


def test_timeout_after_commit_is_resolved_by_inspection_not_reupload():
    store = FakeBinaryObjectStore()
    store.fail_after_create = True
    try:
        store.create("assets/ambiguous.bin", b"committed")
    except TimeoutError:
        pass
    else:
        raise AssertionError("injected timeout did not occur")
    observed = store.inspect("assets/ambiguous.bin")
    assert observed.size_bytes == len(b"committed")
    assert observed.sha256 == hashlib.sha256(b"committed").hexdigest()
    assert store.read("assets/ambiguous.bin") == b"committed"


def test_delete_requires_exact_content_identity():
    store = FakeBinaryObjectStore()
    evidence = store.create("trash/item.bin", b"original")
    try:
        store.delete("trash/item.bin", expected_sha256="0" * 64)
    except ValueError as exc:
        assert "refusing deletion" in str(exc)
    else:
        raise AssertionError("mismatched identity was deleted")
    assert store.delete_calls == 0
    store.delete("trash/item.bin", expected_sha256=evidence.sha256)
    try:
        store.inspect("trash/item.bin")
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("object still exists after verified deletion")


def test_unsafe_paths_are_rejected():
    store = FakeBinaryObjectStore()
    for path in ("../escape", "/absolute", ".git/config", "assets\\bad"):
        try:
            store.create(path, b"x")
        except ValueError:
            continue
        raise AssertionError(f"unsafe path accepted: {path}")
