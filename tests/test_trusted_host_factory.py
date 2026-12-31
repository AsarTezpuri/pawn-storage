from datetime import datetime, timezone, timedelta

import pytest

from pawn_storage.project import ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy
from pawn_storage.persistence import StoredProjectRegistration
from pawn_storage.trusted_host import TrustedHostProjectResolver
from pawn_storage.trusted_host_factory import (
    GitHubTrustedHostProductionPipelineFactory,
    TrustedHostStorageFactoryError,
)


NOW = datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc)


def registration():
    return ProjectRegistration(
        project_id="talesmith", project_code="ts",
        repository_owner="TasavvurSmith", repository_name="ResourceMason-TS",
        default_branch="main",
        required_paths=(
            "assets", "previews", "registry/records", "registry/state",
            "operations/bulk-results", "final-videos", "operations",
        ),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata", allowed_purpose_codes=("bg", "fu"),
        allowed_file_type_codes=("img", "vid"), status=ProjectStatus.ACTIVE,
        created_at=NOW, updated_at=NOW,
    )


class RegistrationStore:
    owner = "TasavvurSmith"
    repository = "ResourceMason-TS"
    branch = "main"
    path = "registry/project.json"

    def __init__(self):
        self.value = StoredProjectRegistration(registration(), "registration-sha")

    def load(self):
        return self.value


class Transport:
    def request(self, method, url, *, json=None):
        raise AssertionError("construction tests must not perform provider requests")


class QueueLease:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def make_factory(**changes):
    resolver = TrustedHostProjectResolver(
        store=RegistrationStore(), project_id="talesmith",
        repository_owner="TasavvurSmith", repository_name="ResourceMason-TS",
        default_branch="main", registration_path="registry/project.json",
        clock=lambda: NOW,
    )
    guards = []

    def guard_factory(project):
        guards.append(project.project_id)
        return QueueLease()

    values = dict(
        project_resolver=resolver, transport=Transport(),
        asset_root="assets", preview_root="previews",
        registry_root="registry/records", archive_root="operations/bulk-results",
        final_video_root="final-videos",
        mutation_guard_factory=guard_factory,
        pipeline_runner=lambda context, actor, admission, request: None,
        clock=lambda: NOW,
    )
    values.update(changes)
    return GitHubTrustedHostProductionPipelineFactory(**values), guards


def test_factory_builds_inventory_from_fresh_registration_and_fixed_roots():
    factory, _ = make_factory()
    context = factory.project_resolver.load_active()
    loader = factory.build_inventory_loader(context)

    assert loader.registration is context.registration
    assert loader.roots == {
        "asset_root": "assets",
        "preview_root": "previews",
        "registry_root": "registry/records",
        "archive_root": "operations/bulk-results",
        "final_video_root": "final-videos",
    }


def test_factory_binds_quota_store_and_policy_to_resolved_registration():
    factory, guards = make_factory()
    context = factory.project_resolver.load_active()
    admission = factory.build_admission_service(context)
    store = admission.quota_admission.store

    assert store.owner == context.registration.repository_owner
    assert store.repository == context.registration.repository_name
    assert store.branch == context.registration.default_branch
    assert store.project_id == context.registration.project_id
    assert store.path == "registry/state/quota-reservations.json"
    assert admission.policy == context.registration.quota_policy
    assert guards == ["talesmith"]


def test_factory_rejects_quota_ledger_outside_registered_roots():
    factory, _ = make_factory(quota_ledger_path="outside/quota.json")
    context = factory.project_resolver.load_active()

    with pytest.raises(TrustedHostStorageFactoryError, match="outside registered"):
        factory.build_admission_service(context)


def test_factory_requires_a_real_project_queue_lease():
    factory, _ = make_factory(mutation_guard_factory=lambda project: object())
    context = factory.project_resolver.load_active()

    with pytest.raises(TrustedHostStorageFactoryError, match="queue lease"):
        factory.build_admission_service(context)


def test_build_returns_production_entrypoint_with_factory_owned_callbacks():
    factory, _ = make_factory()
    service = factory.build()

    assert service.project_resolver is factory.project_resolver
    assert service.pipeline_runner is factory.pipeline_runner
    assert service.usage_snapshot_loader.__name__ == "<lambda>"
    assert service.admission_service_factory == factory.build_admission_service


class BinaryBackend:
    provider_id = "github-contents"

    def read(self, path):
        raise FileNotFoundError(path)

    def create(self, path, content, *, message):
        raise AssertionError("construction tests must not create archives")


class ObjectExecutor:
    def __init__(self):
        self.backend = BinaryBackend()


class RecordStore:
    def load(self):
        return None


class LifecycleCoordinator:
    def __init__(self, project):
        self.project_id = project.project_id
        self.project_registration = project
        self.record_store = RecordStore()
        self.object_executor = ObjectExecutor()

    def execute(self, **kwargs):
        return kwargs


def test_archive_lifecycle_factory_wraps_only_matching_trusted_coordinator():
    factory, guards = make_factory()
    context = factory.project_resolver.load_active()
    coordinator = LifecycleCoordinator(context.registration)
    wrapped_factory = factory.wrap_lifecycle_coordinator_factory(
        lambda selected: coordinator
    )
    from pawn_storage.archive_deletion import ArchiveBeforeDeleteService

    wrapped = wrapped_factory(context)
    assert isinstance(wrapped, ArchiveBeforeDeleteService)
    assert wrapped.coordinator is coordinator
    assert wrapped.exporter.backend is coordinator.object_executor.backend
    assert wrapped.quota_admission.store.repository == "ResourceMason-TS"
    assert guards == ["talesmith"]


def test_archive_lifecycle_factory_rejects_foreign_coordinator_binding():
    factory, _ = make_factory()
    context = factory.project_resolver.load_active()
    foreign = LifecycleCoordinator(registration())
    foreign.project_id = "other-project"

    wrapped_factory = factory.wrap_lifecycle_coordinator_factory(
        lambda selected: foreign
    )
    with pytest.raises(TrustedHostStorageFactoryError, match="not bound"):
        wrapped_factory(context)


def test_build_lifecycle_service_installs_archive_decorator_behind_auth_boundary():
    factory, _ = make_factory()
    coordinator_factory = lambda context: LifecycleCoordinator(context.registration)
    service = factory.build_lifecycle_service(coordinator_factory=coordinator_factory)

    assert service.project_resolver is factory.project_resolver
    assert service.coordinator_factory is not coordinator_factory
