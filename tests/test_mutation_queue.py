import threading
import time

import pytest

from pawn_storage.mutation_queue import ProjectMutationQueue


def wait_for_tickets(queue, project_id, expected, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with queue._condition:
            state = queue._projects.get(project_id)
            if state is not None and state.next_ticket >= expected:
                return
        threading.Event().wait(0.001)
    raise AssertionError(f"{expected} queue tickets were not registered")


def test_same_project_mutations_are_serialized():
    queue = ProjectMutationQueue()
    entered = threading.Event()
    completed = threading.Event()

    with queue.hold("project-a"):
        def worker():
            with queue.hold("project-a"):
                entered.set()
            completed.set()

        thread = threading.Thread(target=worker)
        thread.start()
        wait_for_tickets(queue, "project-a", 2)
        assert not entered.is_set()
        assert not completed.is_set()

    thread.join(timeout=3)
    assert not thread.is_alive()
    assert entered.is_set() and completed.is_set()


def test_different_projects_can_proceed_concurrently():
    queue = ProjectMutationQueue()
    entered_b = threading.Event()

    with queue.hold("project-a"):
        def worker():
            with queue.hold("project-b"):
                entered_b.set()

        thread = threading.Thread(target=worker)
        thread.start()
        assert entered_b.wait(timeout=3)

    thread.join(timeout=3)
    assert not thread.is_alive()


def test_waiters_acquire_same_project_in_fifo_ticket_order():
    queue = ProjectMutationQueue()
    order = []
    started = [threading.Event(), threading.Event(), threading.Event()]

    with queue.hold("project-a"):
        threads = []
        for index in range(3):
            def worker(item=index):
                started[item].set()
                with queue.hold("project-a"):
                    order.append(item)

            thread = threading.Thread(target=worker)
            thread.start()
            threads.append(thread)
            assert started[index].wait(timeout=3)
            wait_for_tickets(queue, "project-a", index + 2)

        assert order == []

    for thread in threads:
        thread.join(timeout=3)
        assert not thread.is_alive()
    assert order == [0, 1, 2]


def test_exception_inside_lease_releases_project_queue():
    queue = ProjectMutationQueue()
    with pytest.raises(RuntimeError, match="operation failed"):
        with queue.hold("project-a"):
            raise RuntimeError("operation failed")

    acquired = threading.Event()
    with queue.hold("project-a"):
        acquired.set()
    assert acquired.is_set()


def test_same_thread_reentrant_acquisition_is_rejected_without_deadlock():
    queue = ProjectMutationQueue()
    with queue.hold("project-a"):
        with pytest.raises(RuntimeError, match="not re-entrant"):
            with queue.hold("project-a"):
                pytest.fail("re-entrant lease unexpectedly acquired")


def test_lease_cannot_be_entered_twice_concurrently_or_reused_while_held():
    queue = ProjectMutationQueue()
    lease = queue.hold("project-a")
    with lease:
        with pytest.raises(RuntimeError, match="more than once"):
            lease.__enter__()
    with lease:
        pass


@pytest.mark.parametrize("project_id", ["", "   ", None, "bad\x00id"])
def test_invalid_project_ids_are_rejected(project_id):
    with pytest.raises(ValueError):
        ProjectMutationQueue().hold(project_id)


def test_queue_state_is_cleaned_after_last_waiter_leaves():
    queue = ProjectMutationQueue()
    with queue.hold("project-a"):
        pass
    assert "project-a" not in queue._projects



def test_reusable_guard_serializes_concurrent_threads_and_can_be_reused():
    queue = ProjectMutationQueue()
    guard = queue.guard("project-a")
    entered = threading.Event()
    release = threading.Event()
    second_entered = threading.Event()

    def first():
        with guard:
            entered.set()
            assert release.wait(timeout=3)

    def second():
        assert entered.wait(timeout=3)
        with guard:
            second_entered.set()

    one = threading.Thread(target=first)
    two = threading.Thread(target=second)
    one.start()
    two.start()
    assert entered.wait(timeout=3)
    time.sleep(0.02)
    assert not second_entered.is_set()
    release.set()
    one.join(timeout=3)
    two.join(timeout=3)
    assert not one.is_alive() and not two.is_alive()
    assert second_entered.is_set()

    with guard:
        pass
    assert "project-a" not in queue._projects


def test_process_local_guard_factory_reuses_one_queue_across_service_builds():
    from types import SimpleNamespace

    from pawn_storage.mutation_queue import build_process_local_mutation_guard_factory

    queue = ProjectMutationQueue()
    factory = build_process_local_mutation_guard_factory(queue)
    first_guard = factory(SimpleNamespace(project_id="project-a"))
    second_guard = factory(SimpleNamespace(project_id="project-a"))

    entered = threading.Event()
    release = threading.Event()
    second_entered = threading.Event()

    def worker():
        with second_guard:
            second_entered.set()

    with first_guard:
        thread = threading.Thread(target=worker)
        thread.start()
        assert not second_entered.wait(timeout=0.05)
        release.set()

    thread.join(timeout=3)
    assert not thread.is_alive()
    assert second_entered.is_set()


def test_process_local_guard_factory_rejects_non_queue_dependency():
    from pawn_storage.mutation_queue import build_process_local_mutation_guard_factory

    with pytest.raises(ValueError, match="ProjectMutationQueue"):
        build_process_local_mutation_guard_factory(object())


def test_process_local_guard_factory_rejects_registration_without_project_id():
    from pawn_storage.mutation_queue import build_process_local_mutation_guard_factory

    factory = build_process_local_mutation_guard_factory(ProjectMutationQueue())
    with pytest.raises(ValueError, match="project_id"):
        factory(object())
