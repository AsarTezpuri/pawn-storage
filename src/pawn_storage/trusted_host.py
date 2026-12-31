"""Trusted-host resolution of an active, allowlisted project registration.

The resolver is read-only. Repository coordinates are pinned by trusted-host
configuration rather than accepted from an upload request or blindly trusted
from the registration document.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Protocol

from .host_auth import AuthenticatedHostActor, HostActorAuthenticationError
from .lifecycle import InvalidAssetTransitionError
from .persistence import StoredProjectRegistration
from .project import ProjectRegistration, ProjectStatus
from .production_admission import ProductionPipelineAdmissionService
from .quota_admission import MeasuredUsageSnapshot


class TrustedProjectResolutionError(RuntimeError):
    """Base class for trusted-host project resolution failures."""


class TrustedProjectNotRegisteredError(TrustedProjectResolutionError):
    """No authoritative registration exists for the configured project."""


class TrustedProjectBindingError(TrustedProjectResolutionError):
    """The stored registration does not match trusted-host allowlisted identity."""


class TrustedProjectInactiveError(TrustedProjectResolutionError):
    """The project is suspended or archived and cannot accept new work."""


@dataclass(frozen=True, slots=True)
class TrustedHostProjectContext:
    """A validated registration snapshot returned by the trusted host."""

    registration: ProjectRegistration
    registration_blob_sha: str
    loaded_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.registration, ProjectRegistration):
            raise ValueError("registration must be a ProjectRegistration")
        if not isinstance(self.registration_blob_sha, str) or not self.registration_blob_sha.strip():
            raise ValueError("registration_blob_sha must be non-empty")
        if not isinstance(self.loaded_at, datetime) or self.loaded_at.tzinfo is None or self.loaded_at.utcoffset() is None:
            raise ValueError("loaded_at must be timezone-aware")

    def assert_fresh(self, *, at: datetime, max_age: timedelta) -> None:
        """Reject contexts from the future or older than the host's freshness limit."""
        if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("validation time must be timezone-aware")
        if not isinstance(max_age, timedelta) or max_age <= timedelta(0):
            raise ValueError("max_age must be a positive timedelta")
        age = at - self.loaded_at
        if age < timedelta(0) or age > max_age:
            raise TrustedProjectResolutionError("trusted project context is stale")


class ProjectRegistrationReader(Protocol):
    def load(self) -> StoredProjectRegistration | None:
        """Load the authoritative project registration."""


class TrustedHostProjectResolver:
    """Resolve one project using trusted-host-pinned repository coordinates.

    Call load_active for each new protected operation. The resolver deliberately
    does not cache registration state, so suspension/archive changes are observed
    on the next operation. It never creates or updates registrations.
    """

    def __init__(
        self,
        *,
        store: ProjectRegistrationReader,
        project_id: str,
        repository_owner: str,
        repository_name: str,
        default_branch: str,
        registration_path: str,
        clock: Callable[[], datetime],
    ) -> None:
        if store is None or not callable(getattr(store, "load", None)):
            raise ValueError("store must provide load()")
        for name, value in (
            ("project_id", project_id),
            ("repository_owner", repository_owner),
            ("repository_name", repository_name),
            ("default_branch", default_branch),
            ("registration_path", registration_path),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if (
            not isinstance(registration_path, str)
            or registration_path.startswith("/")
            or "\\" in registration_path
            or "\x00" in registration_path
            or any(part in {"", ".", ".."} for part in registration_path.split("/"))
        ):
            raise ValueError("registration_path must be a safe repository-relative POSIX path")
        expected_store_binding = {
            "owner": repository_owner,
            "repository": repository_name,
            "branch": default_branch,
            "path": registration_path,
        }
        for attribute, expected in expected_store_binding.items():
            actual = getattr(store, attribute, None)
            if actual != expected:
                raise TrustedProjectBindingError(
                    f"registration store {attribute} does not match trusted-host configuration"
                )
        if not callable(clock):
            raise ValueError("clock must be callable")
        self.store = store
        self.project_id = project_id
        self.repository_owner = repository_owner
        self.repository_name = repository_name
        self.default_branch = default_branch
        self.registration_path = registration_path
        self.clock = clock

    def load_active(self) -> TrustedHostProjectContext:
        """Load, validate and return the current active project registration."""
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        try:
            stored = self.store.load()
        except Exception as exc:
            raise TrustedProjectResolutionError(
                "authoritative project registration could not be loaded"
            ) from exc
        if stored is None:
            raise TrustedProjectNotRegisteredError(
                "project has no authoritative registration"
            )
        if not isinstance(stored, StoredProjectRegistration):
            raise TrustedProjectBindingError(
                "registration store returned an invalid stored registration"
            )
        registration = stored.registration
        if registration.project_id != self.project_id:
            raise TrustedProjectBindingError(
                "stored registration project ID does not match trusted-host configuration"
            )
        if (
            registration.repository_owner != self.repository_owner
            or registration.repository_name != self.repository_name
            or registration.default_branch != self.default_branch
        ):
            raise TrustedProjectBindingError(
                "stored asset repository does not match trusted-host allowlist"
            )
        if registration.status is not ProjectStatus.ACTIVE:
            raise TrustedProjectInactiveError(
                f"project registration is {registration.status.value}"
            )
        return TrustedHostProjectContext(
            registration=registration,
            registration_blob_sha=stored.blob_sha,
            loaded_at=now,
        )


class TrustedHostAssetUploadService:
    """Authenticated upload entrypoint that resolves current project state per call.

    The trusted-host factory receives only a validated project context and must
    construct project-bound stores without performing provider writes. The
    resulting coordinator must carry the exact registration from that context.
    """

    def __init__(
        self,
        *,
        project_resolver: TrustedHostProjectResolver,
        coordinator_factory: Callable[[TrustedHostProjectContext], object],
        clock: Callable[[], datetime],
        max_context_age: timedelta = timedelta(seconds=60),
    ) -> None:
        if not isinstance(project_resolver, TrustedHostProjectResolver):
            raise ValueError("project_resolver must be a TrustedHostProjectResolver")
        if not callable(coordinator_factory) or not callable(clock):
            raise ValueError("coordinator_factory and clock must be callable")
        if not isinstance(max_context_age, timedelta) or max_context_age <= timedelta(0):
            raise ValueError("max_context_age must be a positive timedelta")
        self.project_resolver = project_resolver
        self.coordinator_factory = coordinator_factory
        self.clock = clock
        self.max_context_age = max_context_age

    def upload(
        self,
        actor: AuthenticatedHostActor,
        operation_id: str,
        **upload_arguments: object,
    ):
        """Authenticate project scope, resolve active config, then delegate upload."""
        if not isinstance(actor, AuthenticatedHostActor):
            raise HostActorAuthenticationError(
                "a verified authenticated host actor context is required"
            )
        context = self.project_resolver.load_active()
        now = self.clock()
        context.assert_fresh(at=now, max_age=self.max_context_age)
        actor.assert_valid_for(project_id=context.registration.project_id, at=now)

        coordinator = self.coordinator_factory(context)
        if getattr(coordinator, "registration", None) != context.registration:
            raise TrustedProjectBindingError(
                "upload coordinator registration differs from the resolved project context"
            )
        upload = getattr(coordinator, "upload", None)
        if not callable(upload):
            raise TrustedProjectBindingError(
                "trusted-host coordinator factory did not return an upload coordinator"
            )

        # Re-check actor validity after adapter construction, immediately before
        # handing control to the operation that can write provider state.
        now = self.clock()
        context.assert_fresh(at=now, max_age=self.max_context_age)
        actor.assert_valid_for(project_id=context.registration.project_id, at=now)
        return upload(operation_id, **upload_arguments)


class TrustedHostLifecycleService:
    """Authenticated lifecycle entrypoint bound to a freshly resolved project."""

    def __init__(
        self,
        *,
        project_resolver: TrustedHostProjectResolver,
        coordinator_factory: Callable[[TrustedHostProjectContext], object],
        clock: Callable[[], datetime],
        max_context_age: timedelta = timedelta(seconds=60),
    ) -> None:
        if not isinstance(project_resolver, TrustedHostProjectResolver):
            raise ValueError("project_resolver must be a TrustedHostProjectResolver")
        if not callable(coordinator_factory) or not callable(clock):
            raise ValueError("coordinator_factory and clock must be callable")
        if not isinstance(max_context_age, timedelta) or max_context_age <= timedelta(0):
            raise ValueError("max_context_age must be a positive timedelta")
        self.project_resolver = project_resolver
        self.coordinator_factory = coordinator_factory
        self.clock = clock
        self.max_context_age = max_context_age

    def execute(
        self,
        actor: AuthenticatedHostActor,
        *,
        asset_id: str,
        target,
        operation_id: str,
        expected_asset_revision: int,
        reason: str,
        creator_approval=None,
        archive_path: str | None = None,
    ):
        """Resolve current project and actor immediately before lifecycle execution."""
        if not isinstance(actor, AuthenticatedHostActor):
            raise HostActorAuthenticationError(
                "a verified authenticated host actor context is required"
            )
        if getattr(target, "value", target) == "trash":
            raise InvalidAssetTransitionError(
                "Active → Trash writes are disabled at the trusted-host boundary; use approved permanent cleanup"
            )
        context = self.project_resolver.load_active()
        now = self.clock()
        context.assert_fresh(at=now, max_age=self.max_context_age)
        actor.assert_valid_for(project_id=context.registration.project_id, at=now)

        coordinator = self.coordinator_factory(context)
        if (
            getattr(coordinator, "project_id", None) != context.registration.project_id
            or getattr(coordinator, "project_registration", None) != context.registration
        ):
            raise TrustedProjectBindingError(
                "lifecycle coordinator is not bound to the resolved project registration"
            )
        execute = getattr(coordinator, "execute", None)
        if not callable(execute):
            raise TrustedProjectBindingError(
                "trusted-host factory did not return a lifecycle coordinator"
            )

        now = self.clock()
        context.assert_fresh(at=now, max_age=self.max_context_age)
        actor.assert_valid_for(project_id=context.registration.project_id, at=now)
        arguments = dict(
            asset_id=asset_id,
            target=target,
            operation_id=operation_id,
            expected_asset_revision=expected_asset_revision,
            reason=reason,
            actor=actor,
            at=now,
            creator_approval=creator_approval,
        )
        if archive_path is not None:
            arguments["archive_path"] = archive_path
        return execute(**arguments)



class TrustedHostProductionPipelineService:
    """Authenticate and bind production admission before provider work is invoked."""

    def __init__(
        self,
        *,
        project_resolver: TrustedHostProjectResolver,
        admission_service_factory: Callable[[TrustedHostProjectContext], object],
        usage_snapshot_loader: Callable[[TrustedHostProjectContext], MeasuredUsageSnapshot],
        pipeline_runner: Callable[[TrustedHostProjectContext, AuthenticatedHostActor, object, object], object],
        clock: Callable[[], datetime],
        max_context_age: timedelta = timedelta(seconds=60),
    ) -> None:
        if not isinstance(project_resolver, TrustedHostProjectResolver):
            raise ValueError("project_resolver must be a TrustedHostProjectResolver")
        if not callable(admission_service_factory) or not callable(usage_snapshot_loader) or not callable(pipeline_runner) or not callable(clock):
            raise ValueError("admission_service_factory, usage_snapshot_loader, pipeline_runner and clock must be callable")
        if not isinstance(max_context_age, timedelta) or max_context_age <= timedelta(0):
            raise ValueError("max_context_age must be a positive timedelta")
        self.project_resolver = project_resolver
        self.admission_service_factory = admission_service_factory
        self.usage_snapshot_loader = usage_snapshot_loader
        self.pipeline_runner = pipeline_runner
        self.clock = clock
        self.max_context_age = max_context_age

    def execute(
        self,
        actor: AuthenticatedHostActor,
        *,
        operation_id: str,
        estimate,
        pipeline_request,
    ):
        """Resolve actor/project, measure inventory, reserve, then run trusted pipeline."""
        if not isinstance(actor, AuthenticatedHostActor):
            raise HostActorAuthenticationError(
                "a verified authenticated host actor context is required"
            )
        context = self.project_resolver.load_active()
        now = self.clock()
        context.assert_fresh(at=now, max_age=self.max_context_age)
        actor.assert_valid_for(project_id=context.registration.project_id, at=now)

        # Inventory is loaded by a trusted host adapter, never supplied by the
        # caller. Missing or malformed measurements fail closed before admission.
        try:
            snapshot = self.usage_snapshot_loader(context)
        except Exception as exc:
            raise TrustedProjectResolutionError(
                "verified project storage inventory could not be measured"
            ) from exc
        if not isinstance(snapshot, MeasuredUsageSnapshot):
            raise TrustedProjectBindingError(
                "trusted inventory loader did not return a MeasuredUsageSnapshot"
            )

        admission_service = self.admission_service_factory(context)
        if not isinstance(admission_service, ProductionPipelineAdmissionService):
            raise TrustedProjectBindingError(
                "trusted-host factory did not return a production pipeline admission service"
            )
        registration = context.registration
        if (
            admission_service.project_id != registration.project_id
            or admission_service.policy != registration.quota_policy
        ):
            raise TrustedProjectBindingError(
                "production admission service project or quota policy does not match registration"
            )
        ledger_store = admission_service.quota_admission.store
        expected_binding = {
            "owner": registration.repository_owner,
            "repository": registration.repository_name,
            "branch": registration.default_branch,
            "project_id": registration.project_id,
        }
        for attribute, expected in expected_binding.items():
            if getattr(ledger_store, attribute, None) != expected:
                raise TrustedProjectBindingError(
                    f"production quota ledger {attribute} does not match trusted project registration"
                )
        ledger_path = getattr(ledger_store, "path", None)
        if (
            not isinstance(ledger_path, str) or not ledger_path.strip()
            or ledger_path.startswith("/") or "\\" in ledger_path or "\\x00" in ledger_path
            or any(part in {"", ".", ".."} for part in ledger_path.split("/"))
            or not any(
                ledger_path == root or ledger_path.startswith(root.rstrip("/") + "/")
                for root in registration.required_paths
            )
        ):
            raise TrustedProjectBindingError(
                "production quota ledger path is outside registered project roots"
            )

        def guarded_pipeline(admission):
            # Reservation persistence may take time. Revalidate the actor and
            # project context immediately before the first provider callback.
            callback_time = self.clock()
            context.assert_fresh(at=callback_time, max_age=self.max_context_age)
            actor.assert_valid_for(project_id=registration.project_id, at=callback_time)
            return self.pipeline_runner(context, actor, admission, pipeline_request)

        return admission_service.execute(
            operation_id,
            estimate=estimate,
            snapshot=snapshot,
            now=now,
            run_pipeline=guarded_pipeline,
        )
