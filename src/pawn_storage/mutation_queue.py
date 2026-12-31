"""Process-local FIFO single-writer queues scoped by project."""

from __future__ import annotations

from dataclasses import dataclass, field
import threading


@dataclass(slots=True)
class _ProjectQueueState:
    next_ticket: int = 0
    serving_ticket: int = 0
    owner_thread_id: int | None = None
    cancelled_tickets: set[int] = field(default_factory=set)


class ProjectMutationQueue:
    """Serialize synchronous mutations per project, in FIFO ticket order.

    This queue is process-local. It is not a distributed lock and cannot
    coordinate separate processes, containers or machines.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._projects: dict[str, _ProjectQueueState] = {}

    @staticmethod
    def _validate_project_id(project_id: str) -> None:
        if not isinstance(project_id, str) or not project_id.strip() or "\x00" in project_id:
            raise ValueError("project_id must be a non-empty string without NUL characters")

    def hold(self, project_id: str) -> "_ProjectMutationLease":
        """Return a one-shot context manager for this project's FIFO queue slot."""
        self._validate_project_id(project_id)
        return _ProjectMutationLease(self, project_id)

    def guard(self, project_id: str) -> "_ReusableProjectMutationGuard":
        """Return a reusable, thread-safe context manager bound to one project."""
        self._validate_project_id(project_id)
        return _ReusableProjectMutationGuard(self, project_id)

    def _acquire(self, project_id: str) -> tuple[_ProjectQueueState, int, int]:
        thread_id = threading.get_ident()
        with self._condition:
            state = self._projects.setdefault(project_id, _ProjectQueueState())
            if state.owner_thread_id == thread_id:
                raise RuntimeError("project mutation queue is not re-entrant")
            ticket = state.next_ticket
            state.next_ticket += 1
            try:
                while ticket != state.serving_ticket or state.owner_thread_id is not None:
                    self._condition.wait()
            except BaseException:
                state.cancelled_tickets.add(ticket)
                self._advance_cancelled(state)
                self._cleanup(project_id, state)
                self._condition.notify_all()
                raise
            state.owner_thread_id = thread_id
            return state, ticket, thread_id

    def _release(
        self, project_id: str, state: _ProjectQueueState, ticket: int, thread_id: int
    ) -> None:
        with self._condition:
            current = self._projects.get(project_id)
            if current is not state or state.owner_thread_id != thread_id:
                raise RuntimeError("project mutation queue lease is not owned by this thread")
            if ticket != state.serving_ticket:
                raise RuntimeError("project mutation queue ticket is out of order")
            state.owner_thread_id = None
            state.serving_ticket += 1
            self._advance_cancelled(state)
            self._cleanup(project_id, state)
            self._condition.notify_all()

    @staticmethod
    def _advance_cancelled(state: _ProjectQueueState) -> None:
        while state.serving_ticket in state.cancelled_tickets:
            state.cancelled_tickets.remove(state.serving_ticket)
            state.serving_ticket += 1

    def _cleanup(self, project_id: str, state: _ProjectQueueState) -> None:
        if (
            state.owner_thread_id is None
            and state.serving_ticket == state.next_ticket
            and not state.cancelled_tickets
            and self._projects.get(project_id) is state
        ):
            del self._projects[project_id]


class _ProjectMutationLease:
    def __init__(self, queue: ProjectMutationQueue, project_id: str) -> None:
        self._queue = queue
        self._project_id = project_id
        self._state: _ProjectQueueState | None = None
        self._ticket: int | None = None
        self._thread_id: int | None = None

    def __enter__(self) -> "_ProjectMutationLease":
        if self._state is not None:
            raise RuntimeError("a project mutation lease cannot be entered more than once")
        self._state, self._ticket, self._thread_id = self._queue._acquire(self._project_id)
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        if self._state is None or self._ticket is None or self._thread_id is None:
            raise RuntimeError("project mutation lease was not acquired")
        self._queue._release(
            self._project_id, self._state, self._ticket, self._thread_id
        )
        self._state = None
        self._ticket = None
        self._thread_id = None
        return False


class _ReusableProjectMutationGuard:
    """Reusable adapter for services that retain a context-manager guard.

    Each thread gets its own one-shot lease, while the underlying queue still
    rejects same-thread re-entry and serializes all mutations for this project.
    """

    def __init__(self, queue: ProjectMutationQueue, project_id: str) -> None:
        self._queue = queue
        self._project_id = project_id
        self._local = threading.local()

    def __enter__(self) -> "_ReusableProjectMutationGuard":
        if getattr(self._local, "lease", None) is not None:
            raise RuntimeError("project mutation guard is not re-entrant")
        lease = self._queue.hold(self._project_id)
        lease.__enter__()
        self._local.lease = lease
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        lease = getattr(self._local, "lease", None)
        if lease is None:
            raise RuntimeError("project mutation guard was not acquired")
        try:
            return lease.__exit__(exc_type, exc, tb)
        finally:
            del self._local.lease


def build_process_local_mutation_guard_factory(queue: ProjectMutationQueue):
    """Bind trusted project registrations to one shared process-local queue.

    Reuse the returned factory for every storage service in the same host
    process. This is a convenience for single-process deployments only; it
    does not coordinate workers in other processes, containers or machines.
    """
    if not isinstance(queue, ProjectMutationQueue):
        raise ValueError("queue must be a ProjectMutationQueue")

    def build(registration: object):
        project_id = getattr(registration, "project_id", None)
        return queue.guard(project_id)

    return build
