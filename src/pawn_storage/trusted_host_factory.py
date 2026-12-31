"""Trusted construction of GitHub-backed production storage components.

This factory binds inventory and quota persistence to the freshly resolved
project registration. Credentials, the per-project mutation queue, and the
actual production runner remain host-owned injected dependencies.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

from .asset_archive import VerifiedAssetArchiveExporter
from .archive_deletion import ArchiveBeforeDeleteService
from .persistence import ContentsTransport
from .production_admission import ProductionPipelineAdmissionService
from .project import ProjectRegistration
from .quota_admission import QuotaAdmissionService
from .quota_persistence import GitHubContentsQuotaReservationStore
from .repository_inventory import GitHubRepositoryInventoryLoader
from .trusted_host import (
    TrustedHostProjectContext,
    TrustedHostProjectResolver,
    TrustedHostProductionPipelineService,
    TrustedHostLifecycleService,
)


class TrustedHostStorageFactoryError(RuntimeError):
    """Trusted storage components could not be safely constructed."""


class GitHubTrustedHostProductionPipelineFactory:
    """Build a production gate whose inventory and ledger cannot be request supplied.

    The category roots and quota ledger path are fixed host configuration. Every
    operation receives a newly resolved active project context; the factory then
    binds all GitHub stores to that registration's owner, repository and branch.
    """

    def __init__(
        self,
        *,
        project_resolver: TrustedHostProjectResolver,
        transport: ContentsTransport,
        asset_root: str,
        preview_root: str,
        registry_root: str,
        archive_root: str,
        final_video_root: str,
        mutation_guard_factory: Callable[[ProjectRegistration], object],
        pipeline_runner: Callable,
        clock: Callable[[], datetime],
        quota_ledger_path: str = "registry/state/quota-reservations.json",
        max_context_age: timedelta = timedelta(seconds=60),
    ) -> None:
        if not isinstance(project_resolver, TrustedHostProjectResolver):
            raise ValueError("project_resolver must be a TrustedHostProjectResolver")
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport must provide authenticated request()")
        if not callable(mutation_guard_factory) or not callable(pipeline_runner) or not callable(clock):
            raise ValueError("mutation_guard_factory, pipeline_runner and clock must be callable")
        if not isinstance(max_context_age, timedelta) or max_context_age <= timedelta(0):
            raise ValueError("max_context_age must be a positive timedelta")
        self.project_resolver = project_resolver
        self.transport = transport
        self.inventory_roots = {
            "asset_root": asset_root,
            "preview_root": preview_root,
            "registry_root": registry_root,
            "archive_root": archive_root,
            "final_video_root": final_video_root,
        }
        self.quota_ledger_path = quota_ledger_path
        self.mutation_guard_factory = mutation_guard_factory
        self.pipeline_runner = pipeline_runner
        self.clock = clock
        self.max_context_age = max_context_age

    @staticmethod
    def _registration(context: TrustedHostProjectContext) -> ProjectRegistration:
        if not isinstance(context, TrustedHostProjectContext):
            raise TrustedHostStorageFactoryError("a trusted resolved project context is required")
        registration = context.registration
        return registration

    @staticmethod
    def _path_is_registered(path: str, registration: ProjectRegistration) -> bool:
        return (
            isinstance(path, str) and bool(path) and not path.startswith("/")
            and "\\" not in path and "\x00" not in path
            and all(part not in {"", ".", ".."} for part in path.split("/"))
            and any(
                path == root or path.startswith(root.rstrip("/") + "/")
                for root in registration.required_paths
            )
        )

    def build_inventory_loader(
        self, context: TrustedHostProjectContext
    ) -> GitHubRepositoryInventoryLoader:
        """Construct an inventory reader bound to this operation's registration."""
        registration = self._registration(context)
        return GitHubRepositoryInventoryLoader(
            transport=self.transport,
            registration=registration,
            **self.inventory_roots,
            clock=self.clock,
        )

    def build_admission_service(
        self, context: TrustedHostProjectContext
    ) -> ProductionPipelineAdmissionService:
        """Construct the durable quota ledger and admission service for one project."""
        registration = self._registration(context)
        if not self._path_is_registered(self.quota_ledger_path, registration):
            raise TrustedHostStorageFactoryError(
                "quota ledger path is outside registered project roots"
            )
        store = GitHubContentsQuotaReservationStore(
            owner=registration.repository_owner,
            repository=registration.repository_name,
            branch=registration.default_branch,
            project_id=registration.project_id,
            path=self.quota_ledger_path,
            transport=self.transport,
        )
        guard = self.mutation_guard_factory(registration)
        if guard is None or not callable(getattr(guard, "__enter__", None)) or not callable(getattr(guard, "__exit__", None)):
            raise TrustedHostStorageFactoryError(
                "mutation_guard_factory must return a project queue lease/context manager"
            )
        quota = QuotaAdmissionService(
            store, mutation_guard=guard, policy=registration.quota_policy,
        )
        return ProductionPipelineAdmissionService(quota, clock=self.clock)


    def wrap_lifecycle_coordinator_factory(self, coordinator_factory: Callable):
        """Decorate trusted lifecycle coordinators with verified archive-before-delete.

        The archive service shares the coordinator's exact binary backend and
        the same project-bound quota ledger used by production admission. Calls
        without archive_path retain the direct permanent-delete path.
        """
        if not callable(coordinator_factory):
            raise ValueError("coordinator_factory must be callable")

        def build(context: TrustedHostProjectContext):
            registration = self._registration(context)
            coordinator = coordinator_factory(context)
            if (
                getattr(coordinator, "project_id", None) != registration.project_id
                or getattr(coordinator, "project_registration", None) != registration
            ):
                raise TrustedHostStorageFactoryError(
                    "lifecycle coordinator is not bound to the resolved project registration"
                )
            try:
                backend = coordinator.object_executor.backend
                exporter = VerifiedAssetArchiveExporter(backend)
            except Exception as exc:
                raise TrustedHostStorageFactoryError(
                    "lifecycle coordinator does not expose a verified binary backend"
                ) from exc
            admission = self.build_admission_service(context).quota_admission
            return ArchiveBeforeDeleteService(
                coordinator=coordinator,
                exporter=exporter,
                quota_admission=admission,
                usage_snapshot_loader=lambda: self.build_inventory_loader(context).load(),
                clock=self.clock,
            )

        return build

    def build_lifecycle_service(self, *, coordinator_factory: Callable) -> TrustedHostLifecycleService:
        """Build the authenticated lifecycle entrypoint with archive cleanup wired in."""
        return TrustedHostLifecycleService(
            project_resolver=self.project_resolver,
            coordinator_factory=self.wrap_lifecycle_coordinator_factory(coordinator_factory),
            clock=self.clock,
            max_context_age=self.max_context_age,
        )

    def build(self) -> TrustedHostProductionPipelineService:
        """Return the authenticated production entrypoint with factory-owned adapters."""
        return TrustedHostProductionPipelineService(
            project_resolver=self.project_resolver,
            admission_service_factory=self.build_admission_service,
            usage_snapshot_loader=lambda context: self.build_inventory_loader(context).load(),
            pipeline_runner=self.pipeline_runner,
            clock=self.clock,
            max_context_age=self.max_context_age,
        )
