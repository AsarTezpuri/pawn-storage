import base64
from datetime import datetime, timezone

import pytest

from pawn_storage import ProjectRegistration, ProjectStatus, QuotaPolicy
from pawn_storage.persistence import (
    ContentsHTTPError,
    GitHubContentsRegistrationStore,
    RegistrationAlreadyExistsError,
    RegistrationConflictError,
    RegistrationContentError,
    RegistrationPermissionError,
    RegistrationRateLimitError,
)


NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)


def registration():
    return ProjectRegistration(
        project_id="sample-project",
        project_code="sp",
        repository_owner="example",
        repository_name="sample-assets",
        default_branch="main",
        required_paths=("assets", "registry/state"),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata",
        allowed_purpose_codes=("bg", "ch"),
        allowed_file_type_codes=("img", "vid"),
        status=ProjectStatus.ACTIVE,
        created_at=NOW,
        updated_at=NOW,
    )


class FakeTransport:
    def __init__(self):
        self.files = {}
        self.calls = []
        self.failure = None

    def request(self, method, url, *, json=None):
        self.calls.append((method, url, json))
        if self.failure:
            raise self.failure
        if method == "GET":
            key = url.split("?", 1)[0]
            if key not in self.files:
                raise ContentsHTTPError(404, "missing")
            return self.files[key]
        if method == "PUT":
            key = url
            existing = self.files.get(key)
            if existing and not json.get("sha"):
                raise ContentsHTTPError(422, "already exists")
            if existing and json.get("sha") != existing["sha"]:
                raise ContentsHTTPError(409, "stale sha")
            if not existing and json.get("sha"):
                raise ContentsHTTPError(409, "file missing")
            sha = f"blob-{len(self.files) + 1}"
            self.files[key] = {
                "content": json["content"],
                "encoding": "base64",
                "sha": sha,
            }
            return {"content": {"sha": sha}}
        raise AssertionError(method)


def store(transport):
    return GitHubContentsRegistrationStore(
        owner="example",
        repository="sample-assets",
        path="registry/state/project-registration.json",
        branch="main",
        transport=transport,
    )


def test_create_load_and_update_use_blob_sha():
    transport = FakeTransport()
    repo = store(transport)
    assert repo.load() is None
    first_sha = repo.create(registration(), message="register project")
    loaded = repo.load()
    assert loaded.registration == registration()
    assert loaded.blob_sha == first_sha

    updated = registration()
    second_sha = repo.update(updated, expected_sha=first_sha, message="update project")
    assert second_sha != first_sha
    assert transport.calls[-1][2]["sha"] == first_sha
    assert repo.load().blob_sha == second_sha


def test_create_never_overwrites_existing_registration():
    transport = FakeTransport()
    repo = store(transport)
    repo.create(registration(), message="create")
    with pytest.raises(RegistrationAlreadyExistsError):
        repo.create(registration(), message="second create")


def test_stale_sha_is_rejected():
    transport = FakeTransport()
    repo = store(transport)
    repo.create(registration(), message="create")
    with pytest.raises(RegistrationConflictError):
        repo.update(registration(), expected_sha="stale", message="update")


@pytest.mark.parametrize("status, error", [
    (401, RegistrationPermissionError),
    (403, RegistrationPermissionError),
    (429, RegistrationRateLimitError),
    (500, Exception),
])
def test_http_errors_are_mapped(status, error):
    transport = FakeTransport()
    transport.failure = ContentsHTTPError(status)
    with pytest.raises(error):
        store(transport).load()


def test_malformed_remote_document_is_rejected():
    transport = FakeTransport()
    repo = store(transport)
    url = repo._url
    transport.files[url] = {
        "content": base64.b64encode(b"{broken").decode("ascii"),
        "encoding": "base64",
        "sha": "blob",
    }
    with pytest.raises(RegistrationContentError):
        repo.load()


def test_update_requires_sha_and_path_is_safe():
    transport = FakeTransport()
    repo = store(transport)
    with pytest.raises(ValueError):
        repo.update(registration(), expected_sha="", message="update")
    with pytest.raises(ValueError):
        GitHubContentsRegistrationStore(
            owner="example", repository="sample-assets", path="../escape",
            branch="main", transport=transport,
        )
