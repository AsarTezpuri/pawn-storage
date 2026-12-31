from datetime import datetime, timedelta, timezone

import pytest

from pawn_storage.host_auth import AuthenticatedHostActor, HostActorAuthenticationError
from pawn_storage.persistence import StoredProjectRegistration
from pawn_storage.project import CreatorIdentity, ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy
from pawn_storage.lifecycle import InvalidAssetTransitionError
from pawn_storage.production_admission import (
    ProductionOutputEstimate, ProductionPipelineAdmissionService,
    ProductionPipelineCompletion, ProductionPipelineReconciliationRequiredError,
)
from pawn_storage.quota_admission import QuotaAdmissionService, MeasuredUsageSnapshot
from pawn_storage.quota_reservations import QuotaReservationStatus
from pawn_storage.trusted_host import (
    TrustedHostProjectContext,
    TrustedHostAssetUploadService,
    TrustedHostLifecycleService,
    TrustedHostProductionPipelineService,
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
        repository_owner="TasavvurSmith",
        repository_name="ResourceMason-TS",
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
    def __init__(self, stored=None, error=None, **binding):
        self.stored = stored
        self.error = error
        self.calls = 0
        self.owner = binding.get("owner", "TasavvurSmith")
        self.repository = binding.get("repository", "ResourceMason-TS")
        self.branch = binding.get("branch", "main")
        self.path = binding.get("path", "registry/project.json")

    def load(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.stored


def resolver(store, **changes):
    values = dict(
        store=store,
        project_id="talesmith",
        repository_owner="TasavvurSmith",
        repository_name="ResourceMason-TS",
        default_branch="main",
        registration_path="registry/project.json",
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


class UploadCoordinatorStub:
    def __init__(self, registration_value):
        self.registration = registration_value
        self.calls = []

    def upload(self, operation_id, **kwargs):
        self.calls.append((operation_id, kwargs))
        return {"operation_id": operation_id, "accepted": True}


def authenticated_actor(**changes):
    values = dict(
        actor_identity=CreatorIdentity("https://identity.example", "actor-7"),
        project_id="talesmith",
        authenticated_at=NOW - timedelta(seconds=5),
        expires_at=NOW + timedelta(minutes=2),
        authentication_method="oidc",
        verification_reference="proof-ref-7",
    )
    values.update(changes)
    return AuthenticatedHostActor(**values)


def make_upload_service(*, project_status=ProjectStatus.ACTIVE, factory_registration=None):
    project_registration = registration(status=project_status)
    store = RegistrationStore(
        StoredProjectRegistration(project_registration, "registration-blob")
    )
    host_resolver = resolver(store)
    made = []

    def factory(context):
        selected = factory_registration or context.registration
        coordinator = UploadCoordinatorStub(selected)
        made.append(coordinator)
        return coordinator

    service = TrustedHostAssetUploadService(
        project_resolver=host_resolver,
        coordinator_factory=factory,
        clock=lambda: NOW,
    )
    return service, store, made


def test_trusted_host_upload_entrypoint_resolves_project_and_requires_verified_actor():
    service, store, made = make_upload_service()
    result = service.upload(
        authenticated_actor(), "upload-1", scope="story-scope", content=b"asset"
    )
    assert result == {"operation_id": "upload-1", "accepted": True}
    assert store.calls == 1
    assert made[0].calls == [(
        "upload-1", {"scope": "story-scope", "content": b"asset"}
    )]


def test_trusted_host_upload_rejects_missing_or_untyped_actor_before_factory():
    service, store, made = make_upload_service()
    with pytest.raises(HostActorAuthenticationError, match="verified authenticated"):
        service.upload(None, "upload-1")
    assert store.calls == 0
    assert made == []


def test_trusted_host_upload_rejects_cross_project_actor_before_factory():
    service, store, made = make_upload_service()
    with pytest.raises(HostActorAuthenticationError, match="not scoped"):
        service.upload(
            authenticated_actor(project_id="other-project"), "upload-1"
        )
    assert store.calls == 1
    assert made == []


def test_trusted_host_upload_rejects_expired_actor_before_factory():
    service, store, made = make_upload_service()
    with pytest.raises(HostActorAuthenticationError, match="not currently valid"):
        service.upload(
            authenticated_actor(expires_at=NOW), "upload-1"
        )
    assert made == []


def test_trusted_host_upload_rejects_inactive_project_before_factory():
    service, store, made = make_upload_service(project_status=ProjectStatus.SUSPENDED)
    with pytest.raises(TrustedProjectInactiveError):
        service.upload(
            authenticated_actor(expires_at=NOW + timedelta(seconds=10)), "upload-1"
        )
    assert made == []


def test_trusted_host_upload_rejects_coordinator_with_different_registration():
    service, store, made = make_upload_service(
        factory_registration=registration(repository_name="other-repository")
    )
    with pytest.raises(TrustedProjectBindingError, match="differs"):
        service.upload(
            authenticated_actor(expires_at=NOW + timedelta(seconds=10)), "upload-1"
        )
    assert made[0].calls == []


def test_trusted_host_upload_rechecks_actor_after_factory_construction():
    times = iter((NOW, NOW + timedelta(seconds=20)))
    project_registration = registration()
    store = RegistrationStore(
        StoredProjectRegistration(project_registration, "registration-blob")
    )
    host_resolver = resolver(store)
    made = []

    def factory(context):
        coordinator = UploadCoordinatorStub(context.registration)
        made.append(coordinator)
        return coordinator

    service = TrustedHostAssetUploadService(
        project_resolver=host_resolver,
        coordinator_factory=factory,
        clock=lambda: next(times),
    )
    with pytest.raises(HostActorAuthenticationError, match="not currently valid"):
        service.upload(authenticated_actor(expires_at=NOW + timedelta(seconds=10)), "upload-1")
    assert made[0].calls == []


class LifecycleCoordinatorStub:
    def __init__(self, project_registration):
        self.project_registration = project_registration
        self.project_id = project_registration.project_id
        self.calls = []

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {"operation_id": kwargs["operation_id"], "executed": True}


def make_lifecycle_service(*, project_status=ProjectStatus.ACTIVE, coordinator_registration=None):
    project_registration = registration(status=project_status)
    store = RegistrationStore(
        StoredProjectRegistration(project_registration, "registration-blob")
    )
    host_resolver = resolver(store)
    made = []

    def factory(context):
        selected = coordinator_registration or context.registration
        coordinator = LifecycleCoordinatorStub(selected)
        made.append(coordinator)
        return coordinator

    service = TrustedHostLifecycleService(
        project_resolver=host_resolver,
        coordinator_factory=factory,
        clock=lambda: NOW,
    )
    return service, store, made


def test_trusted_host_lifecycle_entrypoint_binds_actor_and_fresh_project_context():
    service, store, made = make_lifecycle_service()
    result = service.execute(
        authenticated_actor(),
        asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
        target="permanently_deleted",
        operation_id="lifecycle-1",
        expected_asset_revision=3,
        reason="unused asset",
    )
    assert result == {"operation_id": "lifecycle-1", "executed": True}
    assert store.calls == 1
    assert made[0].calls[0]["actor"] == authenticated_actor()
    assert made[0].calls[0]["at"] == NOW
    assert made[0].calls[0]["creator_approval"] is None


def test_trusted_host_lifecycle_rejects_legacy_trash_writes_before_project_resolution():
    service, store, made = make_lifecycle_service()
    with pytest.raises(InvalidAssetTransitionError, match="Active → Trash writes are disabled"):
        service.execute(
            authenticated_actor(), asset_id="asset", target="trash",
            operation_id="op", expected_asset_revision=1, reason="legacy trash write",
        )
    assert store.calls == 0
    assert made == []


def test_trusted_host_lifecycle_rejects_unverified_actor_and_inactive_project():
    service, store, made = make_lifecycle_service()
    with pytest.raises(HostActorAuthenticationError, match="verified authenticated"):
        service.execute(None, asset_id="asset", target="permanently_deleted", operation_id="op",
                        expected_asset_revision=1, reason="test")
    assert store.calls == 0

    inactive, _, inactive_made = make_lifecycle_service(
        project_status=ProjectStatus.ARCHIVED
    )
    with pytest.raises(TrustedProjectInactiveError):
        inactive.execute(authenticated_actor(), asset_id="asset", target="permanently_deleted",
                         operation_id="op", expected_asset_revision=1, reason="test")
    assert inactive_made == []


def test_trusted_host_lifecycle_rejects_coordinator_for_another_registration():
    service, _, made = make_lifecycle_service(
        coordinator_registration=registration(repository_name="wrong-repo")
    )
    with pytest.raises(TrustedProjectBindingError, match="not bound"):
        service.execute(authenticated_actor(), asset_id="asset", target="permanently_deleted",
                        operation_id="op", expected_asset_revision=1, reason="test")
    assert made[0].calls == []


@pytest.mark.parametrize(
    "binding",
    [
        {"owner": "attacker"},
        {"repository": "other-assets"},
        {"branch": "untrusted"},
        {"path": "other/project.json"},
    ],
)
def test_registration_store_itself_must_match_trusted_host_repository_and_path(binding):
    store = RegistrationStore(StoredProjectRegistration(registration(), "blob-123"), **binding)
    with pytest.raises(TrustedProjectBindingError, match="registration store"):
        resolver(store)


def test_registration_path_must_be_safe_and_repository_relative():
    with pytest.raises(ValueError, match="safe repository-relative"):
        resolver(RegistrationStore(), registration_path="../outside.json")



class ProductionQuotaStore:
    project_id = "talesmith"
    owner = "TasavvurSmith"
    repository = "ResourceMason-TS"
    branch = "main"
    path = "registry/state/quota-reservations.json"

    def __init__(self):
        self.ledger = None
        self.sha = "quota-sha-0"

    def load(self):
        if self.ledger is None:
            return None
        return type("Stored", (), {"ledger": self.ledger, "blob_sha": self.sha})()

    def create(self, ledger, *, message):
        self.ledger = ledger
        self.sha = "quota-sha-1"
        return self.sha

    def update(self, ledger, *, expected_sha, message):
        assert expected_sha == self.sha
        self.ledger = ledger
        self.sha = f"quota-sha-{len(ledger.reservations) + 2}"
        return self.sha


class ProductionGuard:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def make_production_host(
    *,
    ledger_store=None,
    clock=lambda: NOW,
    service_clock=None,
    max_context_age=timedelta(seconds=60),
    inventory_loader=None,
    pipeline_runner=None,
):
    project_registration = registration()
    registration_store = RegistrationStore(
        StoredProjectRegistration(project_registration, "production-registration-blob")
    )
    host_resolver = resolver(registration_store)
    selected_store = ledger_store or ProductionQuotaStore()
    made = []

    def factory(context):
        quota = QuotaAdmissionService(
            selected_store, mutation_guard=ProductionGuard(),
            policy=context.registration.quota_policy,
        )
        service = ProductionPipelineAdmissionService(
            quota, clock=service_clock or clock,
        )
        made.append(service)
        return service

    host = TrustedHostProductionPipelineService(
        project_resolver=host_resolver,
        admission_service_factory=factory,
        usage_snapshot_loader=inventory_loader or (
            lambda context: MeasuredUsageSnapshot(0, 0, 0, "inventory:trusted", NOW)
        ),
        pipeline_runner=pipeline_runner or (
            lambda context, actor, admission, request: (
                "pipeline-result", ProductionPipelineCompletion(1, "verified-output:default")
            )
        ),
        clock=clock,
        max_context_age=max_context_age,
    )
    return host, registration_store, selected_store, made

def test_trusted_host_production_gate_reserves_before_first_provider_callback():
    estimate = ProductionOutputEstimate(500, 100, 100, 300)
    snapshot = MeasuredUsageSnapshot(1_000, 0, 0, "inventory:verified-1", NOW)
    called = []
    holder = {}

    def pipeline(context, actor, admission, request):
        called.append(admission)
        ledger = holder["ledger"]
        assert ledger.ledger.reserved_bytes == 1_000
        assert ledger.ledger.reservations[0].status is QuotaReservationStatus.RESERVED
        assert request == "story-payload"
        return "final-mp4", ProductionPipelineCompletion(950, "verified-final-mp4:sha256")

    host, registration_store, ledger, made = make_production_host(
        inventory_loader=lambda context: snapshot,
        pipeline_runner=pipeline,
    )
    holder["ledger"] = ledger
    result = host.execute(
        authenticated_actor(), operation_id="trusted-prod-op-0001",
        estimate=estimate, pipeline_request="story-payload",
    )
    assert result.result == "final-mp4"
    assert called and registration_store.calls == 1 and len(made) == 1
    assert ledger.ledger.reservations[0].status is QuotaReservationStatus.COMMITTED


def test_trusted_host_production_gate_rejects_untyped_actor_before_project_or_factory():
    host, registration_store, ledger, made = make_production_host()
    called = []
    with pytest.raises(HostActorAuthenticationError):
        host.execute(
            None, operation_id="trusted-prod-op-0002",
            estimate=ProductionOutputEstimate(1, 1, 1, 1),
            pipeline_request="story",
        )
    assert registration_store.calls == 0
    assert made == [] and ledger.ledger is None and called == []


def test_trusted_host_production_gate_rejects_foreign_ledger_binding():
    foreign = ProductionQuotaStore()
    foreign.repository = "attacker-assets"
    host, registration_store, ledger, made = make_production_host(ledger_store=foreign)
    called = []
    with pytest.raises(TrustedProjectBindingError, match="repository"):
        host.execute(
            authenticated_actor(), operation_id="trusted-prod-op-0003",
            estimate=ProductionOutputEstimate(1, 1, 1, 1),
            pipeline_request="story",
        )
    assert registration_store.calls == 1
    assert len(made) == 1 and ledger.ledger is None and called == []


def test_trusted_host_revalidates_actor_after_reservation_before_provider_callback():
    times = iter((NOW, NOW + timedelta(minutes=3)))
    host_clock = lambda: next(times)
    host, registration_store, ledger, made = make_production_host(
        clock=host_clock,
        service_clock=lambda: NOW + timedelta(minutes=3),
        max_context_age=timedelta(minutes=5),
        pipeline_runner=lambda context, actor, admission, request: called.append(admission),
    )
    called = []
    with pytest.raises(ProductionPipelineReconciliationRequiredError, match="failed after admission"):
        host.execute(
            authenticated_actor(), operation_id="trusted-prod-op-0004",
            estimate=ProductionOutputEstimate(1, 1, 1, 1),
            pipeline_request="story",
        )
    assert registration_store.calls == 1
    assert made and called == []
    assert ledger.ledger.reservations[0].status is QuotaReservationStatus.RECONCILIATION_REQUIRED



def test_trusted_host_rejects_unverified_inventory_before_creating_quota_service():
    host, registration_store, ledger, made = make_production_host(
        inventory_loader=lambda context: None,
    )
    called = []
    with pytest.raises(TrustedProjectBindingError, match="MeasuredUsageSnapshot"):
        host.execute(
            authenticated_actor(), operation_id="trusted-prod-op-0005",
            estimate=ProductionOutputEstimate(1, 1, 1, 1),
            pipeline_request="story",
        )
    assert registration_store.calls == 1
    assert made == [] and ledger.ledger is None and called == []
