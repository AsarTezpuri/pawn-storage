from datetime import datetime, timedelta, timezone

import pytest

from pawn_storage.persistence import StoredProjectRegistration
from pawn_storage.project import ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy
from pawn_storage.trusted_host import (
    TrustedHostProjectContext,
    TrustedHostProjectResolver,
    TrustedProjectBindingError,
    TrustedProjectInactiveError,
    TrustedProjectNotRegisteredError,
    TrustedProjectResolutionError,
)


NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)


def registration(**changes):
    values = dict(
        project_id="talesmith",
        project_code="ts",
        repository_owner="AsarTezpuri",
        repository_name="TS-assets",
        default_branch="main",
        required_paths=("assets", "previews", "registry/records", "registry/state", "audit", "operations"),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata",
        allowed_purpose_codes=("bg", "ch"),
        allowed_file_type_codes=("img", "vid"),
        status=ProjectStatus.ACTIVE,
        created_at=NOW - timedelta(days=1),
        updated_at=NOW - timedelta(days=1),
    )
    values.update(changes)
    return ProjectRegistration(**values)


class RegistrationStore:
    def __init__(self, stored=None, error=None):
        self.stored = stored
        self.error = error
        self.calls = 0

    def load(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.stored


def resolver(store, **changes):
    values = dict(
        store=store,
        project_id="talesmith",
        repository_owner="AsarTezpuri",
        repository_name="TS-assets",
        default_branch="main",
        clock=lambda: NOW,
    )
    values.update(changes)
    return TrustedHostProjectResolver(**values)


def test_resolves_active_registration_only_when_repository_matches_host_allowlist():
    store = RegistrationStore(StoredProjectRegistration(registration(), "blob-123"))
    context = resolver(store).load_active()

    assert context.registration.project_id == "talesmith"
    assert context.registration_blob_sha == "blob-123"
    assert context.loaded_at == NOW
    assert store.calls == 1


def test_missing_registration_fails_closed():
    with pytest.raises(TrustedProjectNotRegisteredError):
        resolver(RegistrationStore()).load_active()


@pytest.mark.parametrize(
    "changes",
    [
        {"project_id": "another-project"},
        {"repository_owner": "untrusted-owner"},
        {"repository_name": "untrusted-assets"},
        {"default_branch": "attacker-branch"},
    ],
)
def test_registration_must_match_trusted_host_pinned_identity(changes):
    store = RegistrationStore(StoredProjectRegistration(registration(**changes), "blob-123"))
    with pytest.raises(TrustedProjectBindingError):
        resolver(store).load_active()


@pytest.mark.parametrize("status", [ProjectStatus.SUSPENDED, ProjectStatus.ARCHIVED])
def test_inactive_project_is_rejected(status):
    store = RegistrationStore(
        StoredProjectRegistration(registration(status=status), "blob-123")
    )
    with pytest.raises(TrustedProjectInactiveError):
        resolver(store).load_active()


def test_registration_store_failure_is_wrapped_and_fails_closed():
    store = RegistrationStore(error=TimeoutError("provider unavailable"))
    with pytest.raises(TrustedProjectResolutionError, match="could not be loaded"):
        resolver(store).load_active()


def test_invalid_store_payload_is_rejected():
    store = RegistrationStore({"registration": registration()})
    with pytest.raises(TrustedProjectBindingError, match="invalid stored"):
        resolver(store).load_active()


def test_context_freshness_rejects_future_and_expired_snapshots():
    context = TrustedHostProjectContext(registration(), "blob-123", NOW)
    context.assert_fresh(at=NOW + timedelta(seconds=30), max_age=timedelta(minutes=1))

    with pytest.raises(TrustedProjectResolutionError, match="stale"):
        context.assert_fresh(at=NOW - timedelta(seconds=1), max_age=timedelta(minutes=1))
    with pytest.raises(TrustedProjectResolutionError, match="stale"):
        context.assert_fresh(at=NOW + timedelta(minutes=2), max_age=timedelta(minutes=1))


def test_resolver_reloads_registration_for_each_operation():
    store = RegistrationStore(StoredProjectRegistration(registration(), "blob-1"))
    host = resolver(store)
    first = host.load_active()
    store.stored = StoredProjectRegistration(
        registration(status=ProjectStatus.SUSPENDED), "blob-2"
    )
    with pytest.raises(TrustedProjectInactiveError):
        host.load_active()
    assert first.registration_blob_sha == "blob-1"
    assert store.calls == 2


def test_resolver_requires_timezone_aware_clock():
    host = resolver(RegistrationStore(), clock=lambda: datetime(2026, 12, 29))
    with pytest.raises(ValueError, match="timezone-aware"):
        host.load_active()
