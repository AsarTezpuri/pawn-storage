import base64
from dataclasses import replace
import hashlib
import json
from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from pawn_storage.audit import AuditEvent, GitHubContentsAuditEventStore
from pawn_storage.creator_approval import (
    CreatorApproval, CreatorApprovalDecision, RegisteredCreatorApprovalVerifier,
)
from pawn_storage.binary_store import BinaryObjectNotFoundError, GitHubContentsBinaryObjectStore
from pawn_storage.operation_envelope import GitHubContentsOperationEnvelopeStore, OperationStatus
from pawn_storage.lifecycle_objects import LifecycleObjectExecutor
from pawn_storage.lifecycle_operation import LifecycleOperationCoordinator
from pawn_storage.persistence import (
    ContentsHTTPError,
    GitHubContentsAssetRecordStore,
    GitHubContentsRegistrationStore,
    RegistrationConflictError,
)
from pawn_storage.counter_persistence import GitHubContentsAssetIdCounterStore
from pawn_storage.allocator import AssetIdAllocator
from pawn_storage.binary_store import GitHubContentsBinaryObjectStore
from pawn_storage.host_auth import AuthenticatedHostActor
from pawn_storage.mutation_queue import ProjectMutationQueue
from pawn_storage.project import CreatorIdentity, ProjectRegistration, ProjectStatus
from pawn_storage.quota import QuotaPolicy
from pawn_storage.quota_admission import MeasuredUsageSnapshot, QuotaAdmissionService
from pawn_storage.quota_persistence import GitHubContentsQuotaReservationStore
from pawn_storage.quota_reservations import QuotaReservationStatus
from pawn_storage.registry import AssetScope, AssetStatus
from pawn_storage.trusted_host import (
    TrustedHostAssetUploadService, TrustedHostLifecycleService, TrustedHostProjectResolver,
)
from pawn_storage.upload_pipeline import AssetUploadCoordinator
from pawn_storage.github_transport import GitHubContentsHTTPTransport
from pawn_storage.github_assertion_replay import GitHubContentsHostAssertionReplayGuard
from pawn_storage.retrieval import AssetUnavailableError, VerifiedAssetRetrievalService


class Response:
    def __init__(self, value):
        self.value = json.dumps(value).encode("utf-8")

    def read(self):
        return self.value


class StatefulGitHubAPI:
    """Small Contents/Blobs API fake exercising the real HTTP transport."""

    def __init__(self):
        self.files = {}
        self.blobs = {}
        self.calls = []

    @staticmethod
    def _blob_sha(content):
        return hashlib.sha1(
            b"blob " + str(len(content)).encode("ascii") + b"\0" + content
        ).hexdigest()

    @staticmethod
    def _http_error(request, status):
        headers = Message()
        headers["X-GitHub-Request-Id"] = f"fake-request-{status}"
        raise HTTPError(
            request.full_url, status, "simulated GitHub response", headers,
            BytesIO(b"simulated response"),
        )

    def open(self, request, timeout):
        self.calls.append(request)
        assert request.get_header("Authorization") == "Bearer integration-token"
        parsed = urlsplit(request.full_url)
        parts = parsed.path.split("/")
        owner, repository = parts[2], parts[3]

        if len(parts) == 4 and request.get_method() == "GET":
            return Response({"full_name": f"{owner}/{repository}"})

        if len(parts) >= 5 and parts[4] == "git" and parts[5] == "blobs":
            sha = parts[6]
            if sha not in self.blobs:
                self._http_error(request, 404)
            return Response({
                "content": base64.b64encode(self.blobs[sha]).decode("ascii"),
                "encoding": "base64",
            })

        if len(parts) < 6 or parts[4] != "contents":
            self._http_error(request, 404)
        path = unquote("/".join(parts[5:]))
        payload = json.loads(request.data.decode("utf-8")) if request.data else {}
        branch = payload.get("branch") or parse_qs(parsed.query).get("ref", ["main"])[0]
        key = (owner, repository, branch, path)
        existing = self.files.get(key)
        method = request.get_method()

        if method == "GET":
            if existing is None:
                self._http_error(request, 404)
            content, sha = existing
            return Response({
                "content": base64.b64encode(content).decode("ascii"),
                "encoding": "base64",
                "sha": sha,
                "size": len(content),
            })

        if method == "PUT":
            expected_sha = payload.get("sha")
            if existing is not None and expected_sha is None:
                self._http_error(request, 422)
            if existing is None and expected_sha is not None:
                self._http_error(request, 409)
            if existing is not None and expected_sha != existing[1]:
                self._http_error(request, 409)
            content = base64.b64decode(payload["content"], validate=True)
            sha = self._blob_sha(content)
            self.files[key] = (content, sha)
            self.blobs[sha] = content
            return Response({"content": {"sha": sha}})

        if method == "DELETE":
            if existing is None:
                self._http_error(request, 404)
            if payload.get("sha") != existing[1]:
                self._http_error(request, 409)
            del self.files[key]
            return Response({"commit": {"sha": "commit-delete"}})

        self._http_error(request, 405)


def make_transport(api):
    return GitHubContentsHTTPTransport(lambda: "integration-token", opener=api)


def make_registration():
    now = datetime(2026, 12, 29, tzinfo=timezone.utc)
    return ProjectRegistration(
        project_id="sample-project",
        project_code="sp",
        repository_owner="example",
        repository_name="sample-assets",
        default_branch="main",
        required_paths=("assets", "registry/state", "audit"),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata",
        allowed_purpose_codes=("bg",),
        allowed_file_type_codes=("img",),
        status=ProjectStatus.ACTIVE,
        created_at=now,
        updated_at=now,
    )



class AcceptSandboxApprovalProof:
    def verify(self, approval):
        return True

def test_registration_store_round_trip_and_conditional_update_over_http_transport():
    api = StatefulGitHubAPI()
    transport = make_transport(api)
    store = GitHubContentsRegistrationStore(
        owner="example", repository="sample-assets",
        path="registry/state/project.json", branch="main", transport=transport,
    )

    assert store.load() is None
    first_sha = store.create(make_registration(), message="create registration")
    assert store.load().blob_sha == first_sha
    with pytest.raises(RegistrationConflictError):
        store.update(make_registration(), expected_sha="stale-blob", message="stale update")
    updated = replace(
        make_registration(), updated_at=make_registration().updated_at + timedelta(seconds=1)
    )
    next_sha = store.update(updated, expected_sha=first_sha, message="conditional update")
    assert next_sha != first_sha
    assert store.load().registration == updated


def test_binary_store_upload_read_delete_and_exact_absence_over_http_transport():
    api = StatefulGitHubAPI()
    store = GitHubContentsBinaryObjectStore(
        owner="example", repository="sample-assets", branch="main",
        transport=make_transport(api),
    )

    receipt = store.create("assets/scene.bin", b"verified bytes", message="upload asset")
    assert receipt.size_bytes == len(b"verified bytes")
    assert store.read("assets/scene.bin") == b"verified bytes"
    assert store.inspect("assets/scene.bin").sha256 == hashlib.sha256(b"verified bytes").hexdigest()

    store.delete(
        "assets/scene.bin",
        expected_sha256=hashlib.sha256(b"verified bytes").hexdigest(),
        message="delete asset",
    )
    absence = store.verify_absent("assets/scene.bin", role="original")
    assert absence.result == "absent_verified"
    assert absence.provider_response_reference == "fake-request-404"


def test_audit_append_is_idempotent_over_http_transport():
    api = StatefulGitHubAPI()
    store = GitHubContentsAuditEventStore(
        owner="example", repository="sample-assets", branch="main",
        transport=make_transport(api),
    )
    event = AuditEvent(
        event_id="audit-event-0001", project_id="sample-project",
        event_type="asset.uploaded", occurred_at=datetime(2026, 12, 29, tzinfo=timezone.utc),
        actor_id="issuer::subject", operation_id="upload-op-0001",
        outcome="success", summary="asset bytes verified",
    )

    first = store.append(event)
    second = store.append(event)

    assert first.event == event
    assert second.event == event
    assert first.blob_sha == second.blob_sha


import pytest

from pawn_storage.github_assertion_replay import GitHubContentsHostAssertionReplayGuard
from pawn_storage.persistence import ContentsHTTPError


def test_github_replay_guard_claims_assertion_once_using_create_only_write():
    api = StatefulGitHubAPI()
    guard = GitHubContentsHostAssertionReplayGuard(
        owner="example", repository="sample-assets", branch="main",
        transport=make_transport(api),
    )
    expiry = datetime(2026, 12, 29, 12, 5, tzinfo=timezone.utc)

    assert guard.claim_once("assertion-replay-0001", expiry) is True
    assert guard.claim_once("assertion-replay-0001", expiry) is False
    assert len(api.files) == 1
    stored_path = next(iter(api.files))[3]
    assert stored_path.startswith("auth/replay/")


def test_github_replay_guard_hashes_ids_and_validates_configuration():
    api = StatefulGitHubAPI()
    guard = GitHubContentsHostAssertionReplayGuard(
        owner="example", repository="sample-assets", branch="main",
        transport=make_transport(api),
    )
    assert guard.claim_path("same-id") == guard.claim_path("same-id")
    assert guard.claim_path("same-id") != guard.claim_path("another-id")
    assert "../unsafe" not in guard.claim_path("../unsafe")
    with pytest.raises(ValueError, match="safe repository-relative"):
        GitHubContentsHostAssertionReplayGuard(
            owner="example", repository="sample-assets", branch="main",
            transport=make_transport(api), root="../unsafe",
        )


def test_github_replay_guard_does_not_accept_unknown_write_outcome():
    class UncertainTransport:
        def request(self, method, url, *, json=None):
            raise RuntimeError("simulated acknowledgement uncertainty")

    guard = GitHubContentsHostAssertionReplayGuard(
        owner="example", repository="sample-assets", branch="main",
        transport=UncertainTransport(),
    )
    with pytest.raises(RuntimeError, match="uncertainty"):
        guard.claim_once(
            "assertion-replay-uncertain",
            datetime(2026, 12, 29, 12, 5, tzinfo=timezone.utc),
        )

def test_trusted_host_upload_composes_real_github_contents_adapters_over_http_transport():
    api = StatefulGitHubAPI()
    transport = make_transport(api)
    now = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
    registration = replace(
        make_registration(),
        required_paths=("assets", "previews", "trash", "registry", "operations", "audit"),
        creator_identity=CreatorIdentity("https://identity.example", "creator-1"),
    )
    registration_store = GitHubContentsRegistrationStore(
        owner="example", repository="sample-assets",
        path="registry/state/project.json", branch="main", transport=transport,
    )
    registration_store.create(registration, message="register sandbox project")

    project_resolver = TrustedHostProjectResolver(
        store=registration_store,
        project_id=registration.project_id,
        repository_owner=registration.repository_owner,
        repository_name=registration.repository_name,
        default_branch=registration.default_branch,
        registration_path="registry/state/project.json",
        clock=lambda: now,
    )
    actor = AuthenticatedHostActor(
        actor_identity=CreatorIdentity("https://identity.example", "creator-1"),
        project_id=registration.project_id,
        authenticated_at=now - timedelta(seconds=5),
        expires_at=now + timedelta(minutes=2),
        authentication_method="oidc",
        verification_reference="sandbox-proof-1",
    )
    queue = ProjectMutationQueue()
    constructed = {}

    def coordinator_factory(context):
        selected = context.registration
        quota_store = GitHubContentsQuotaReservationStore(
            owner=selected.repository_owner,
            repository=selected.repository_name,
            branch=selected.default_branch,
            project_id=selected.project_id,
            transport=transport,
        )
        counter_store = GitHubContentsAssetIdCounterStore(
            owner=selected.repository_owner,
            repository=selected.repository_name,
            branch=selected.default_branch,
            project_id=selected.project_id,
            project_code=selected.project_code,
            transport=transport,
        )
        binary_store = GitHubContentsBinaryObjectStore(
            owner=selected.repository_owner,
            repository=selected.repository_name,
            branch=selected.default_branch,
            transport=transport,
        )
        record_stores = {}

        def record_store_resolver(asset_id):
            store = GitHubContentsAssetRecordStore(
                owner=selected.repository_owner,
                repository=selected.repository_name,
                branch=selected.default_branch,
                path=f"registry/records/{asset_id}.json",
                transport=transport,
            )
            record_stores[asset_id] = store
            return store

        admission = QuotaAdmissionService(
            quota_store,
            mutation_guard=queue.guard(selected.project_id),
            policy=selected.quota_policy,
        )
        coordinator = AssetUploadCoordinator(
            registration=selected,
            allocator=AssetIdAllocator(counter_store),
            quota_admission=admission,
            binary_store=binary_store,
            record_store_resolver=record_store_resolver,
            binary_path_resolver=lambda asset_id, role: (
                f"assets/{asset_id}.bin" if role == "original"
                else f"previews/{asset_id}.jpg"
            ),
            clock=lambda: now,
        )
        constructed.update(
            quota_store=quota_store,
            counter_store=counter_store,
            binary_store=binary_store,
            record_stores=record_stores,
        )
        return coordinator

    service = TrustedHostAssetUploadService(
        project_resolver=project_resolver,
        coordinator_factory=coordinator_factory,
        clock=lambda: now,
    )
    snapshot = MeasuredUsageSnapshot(
        0, 0, 0, "sandbox-inventory-before-upload", now,
    )

    receipt = service.upload(
        actor,
        "sandbox-upload-0001",
        scope=AssetScope("story", "th.fu.mo.ni"),
        purpose_code="bg",
        file_type_code="img",
        original_filename="scene.webp",
        stored_filename="scene.bin",
        mime_type="image/webp",
        extension=".webp",
        original_content=b"verified original bytes",
        preview_content=b"verified preview bytes",
        snapshot=snapshot,
        message="upload sandbox scene",
    )

    asset_id = receipt.record.asset_id
    assert asset_id == "sp-th.fu.mo.ni-bg-img-2912.0001"
    assert receipt.record_blob_sha
    assert receipt.record.sha256 == hashlib.sha256(b"verified original bytes").hexdigest()
    assert receipt.record.preview_sha256 == hashlib.sha256(b"verified preview bytes").hexdigest()
    stored_record = constructed["record_stores"][asset_id].load()
    assert stored_record.record == receipt.record

    # Verify retrieval through the same real Contents transport and project-bound
    # registry/binary adapters used by the upload coordinator.
    retrieval_service = VerifiedAssetRetrievalService(
        project_id=registration.project_id,
        project_code=registration.project_code,
        required_paths=registration.required_paths,
        record_store_resolver=lambda requested_id: constructed["record_stores"][requested_id],
        binary_store=constructed["binary_store"],
    )
    retrieved = retrieval_service.retrieve(asset_id, include_preview=True)
    assert retrieved.record == receipt.record
    assert retrieved.content == b"verified original bytes"
    assert retrieved.preview_content == b"verified preview bytes"

    stored_quota = constructed["quota_store"].load()
    reservation = stored_quota.ledger.reservations[0]
    assert reservation.status is QuotaReservationStatus.COMMITTED
    assert reservation.size_bytes == len(b"verified original bytes") + len(b"verified preview bytes")
    assert stored_quota.ledger.reserved_bytes == 0

    assert constructed["binary_store"].read(f"assets/{asset_id}.bin") == b"verified original bytes"
    assert constructed["binary_store"].read(f"previews/{asset_id}.jpg") == b"verified preview bytes"
    # Registration, quota ledger, Asset ID counter, registry record and two binaries.
    assert len(api.files) == 6

    # Continue through the authenticated lifecycle entrypoint using the same real
    # Contents transport and adapters: move original + preview into Trash.
    record_store = constructed["record_stores"][asset_id]
    envelope_store = GitHubContentsOperationEnvelopeStore(
        owner=registration.repository_owner,
        repository=registration.repository_name,
        branch=registration.default_branch,
        transport=transport,
    )
    audit_store = GitHubContentsAuditEventStore(
        owner=registration.repository_owner,
        repository=registration.repository_name,
        branch=registration.default_branch,
        transport=transport,
    )
    lifecycle_coordinator = LifecycleOperationCoordinator(
        project_id=registration.project_id,
        record_store=record_store,
        envelope_store=envelope_store,
        object_executor=LifecycleObjectExecutor(constructed["binary_store"]),
        audit_store=audit_store,
        mutation_queue=queue,
        dependency_graph_loader=lambda: [record_store.load().record],
        destination_path_resolver=lambda record, target, role: (
            f"trash/{asset_id}.{role}.bin"
            if target is AssetStatus.TRASH
            else (
                f"assets/{asset_id}.bin"
                if role == "original"
                else f"previews/{asset_id}.jpg"
            )
        ),
        project_registration=registration,
        approval_verifier=RegisteredCreatorApprovalVerifier(AcceptSandboxApprovalProof()),
        clock=lambda: now,
    )
    lifecycle_service = TrustedHostLifecycleService(
        project_resolver=project_resolver,
        coordinator_factory=lambda context: lifecycle_coordinator,
        clock=lambda: now,
    )
    lifecycle_result = lifecycle_service.execute(
        actor,
        asset_id=asset_id,
        target=AssetStatus.TRASH,
        operation_id="sandbox-lifecycle-0001",
        expected_asset_revision=1,
        reason="sandbox lifecycle integration test",
    )

    assert lifecycle_result.record.status is AssetStatus.TRASH
    assert lifecycle_result.status is OperationStatus.AUDIT_COMMITTED
    assert record_store.load().record == lifecycle_result.record
    assert constructed["binary_store"].read(f"trash/{asset_id}.original.bin") == b"verified original bytes"
    assert constructed["binary_store"].read(f"trash/{asset_id}.preview.bin") == b"verified preview bytes"
    with pytest.raises(BinaryObjectNotFoundError):
        constructed["binary_store"].read(f"assets/{asset_id}.bin")
    with pytest.raises(BinaryObjectNotFoundError):
        constructed["binary_store"].read(f"previews/{asset_id}.jpg")
    stored_envelope = envelope_store.load("sandbox-lifecycle-0001")
    assert stored_envelope.envelope.status is OperationStatus.AUDIT_COMMITTED
    with pytest.raises(AssetUnavailableError, match="explicit allow_trash"):
        retrieval_service.retrieve(asset_id)
    trashed_retrieval = retrieval_service.retrieve(
        asset_id, include_preview=True, allow_trash=True
    )
    assert trashed_retrieval.content == b"verified original bytes"
    assert trashed_retrieval.preview_content == b"verified preview bytes"

    # Restore through a second authenticated lifecycle operation. This proves
    # the same adapter stack can move the pair back to its registered active roots.
    restore_result = lifecycle_service.execute(
        actor,
        asset_id=asset_id,
        target=AssetStatus.ACTIVE,
        operation_id="sandbox-restore-0001",
        expected_asset_revision=2,
        reason="sandbox lifecycle restore integration test",
    )

    assert restore_result.record.status is AssetStatus.ACTIVE
    assert restore_result.status is OperationStatus.AUDIT_COMMITTED
    assert record_store.load().record == restore_result.record
    assert constructed["binary_store"].read(f"assets/{asset_id}.bin") == b"verified original bytes"
    assert constructed["binary_store"].read(f"previews/{asset_id}.jpg") == b"verified preview bytes"
    with pytest.raises(BinaryObjectNotFoundError):
        constructed["binary_store"].read(f"trash/{asset_id}.original.bin")
    with pytest.raises(BinaryObjectNotFoundError):
        constructed["binary_store"].read(f"trash/{asset_id}.preview.bin")
    restored_envelope = envelope_store.load("sandbox-restore-0001")
    assert restored_envelope.envelope.status is OperationStatus.AUDIT_COMMITTED
    restored_retrieval = retrieval_service.retrieve(asset_id, include_preview=True)
    assert restored_retrieval.content == b"verified original bytes"
    assert restored_retrieval.preview_content == b"verified preview bytes"

    # Return the asset to Trash, then permanently delete only with a creator
    # approval cryptographically verified by the trusted-host adapter.
    final_trash = lifecycle_service.execute(
        actor,
        asset_id=asset_id,
        target=AssetStatus.TRASH,
        operation_id="sandbox-final-trash-0001",
        expected_asset_revision=3,
        reason="sandbox final cleanup preparation",
    )
    assert final_trash.record.status is AssetStatus.TRASH
    approval = CreatorApproval(
        approval_id="sandbox-approval-0001",
        project_id=registration.project_id,
        asset_id=asset_id,
        operation_id="sandbox-delete-0001",
        transition="trash_to_permanently_deleted",
        approver_identity=registration.creator_identity,
        decision=CreatorApprovalDecision.APPROVED,
        approved_at=now,
        scope="exact_asset_operation",
        integrity_reference="sandbox-approval-proof-0001",
        reason="approved sandbox cleanup",
    )
    deleted = lifecycle_service.execute(
        actor,
        asset_id=asset_id,
        target=AssetStatus.PERMANENTLY_DELETED,
        operation_id="sandbox-delete-0001",
        expected_asset_revision=4,
        reason="approved sandbox permanent deletion",
        creator_approval=approval,
    )

    assert deleted.record.status is AssetStatus.PERMANENTLY_DELETED
    assert deleted.status is OperationStatus.AUDIT_COMMITTED
    assert record_store.load().record == deleted.record
    with pytest.raises(BinaryObjectNotFoundError):
        constructed["binary_store"].read(f"trash/{asset_id}.original.bin")
    with pytest.raises(BinaryObjectNotFoundError):
        constructed["binary_store"].read(f"trash/{asset_id}.preview.bin")
    deleted_envelope = envelope_store.load("sandbox-delete-0001")
    assert deleted_envelope.envelope.status is OperationStatus.AUDIT_COMMITTED
    with pytest.raises(AssetUnavailableError, match="permanently deleted"):
        retrieval_service.retrieve(asset_id, include_preview=True, allow_trash=True)

