"""Fail-fast deployment policy for the process-local mutation queue.

The current GitHub-backed persistence adapters do not provide a distributed
fencing primitive. Until a fenced backend is implemented and validated, each
project must have exactly one host process/replica writing to its repository.
"""
from __future__ import annotations

from dataclasses import dataclass


class SingleWriterDeploymentError(ValueError):
    """The declared deployment topology can create multiple project writers."""


@dataclass(frozen=True, slots=True)
class SingleWriterDeployment:
    replicas: int
    worker_processes: int
    autoscaling_enabled: bool


def validate_single_writer_deployment(
    *, replicas: int, worker_processes: int, autoscaling_enabled: bool = False
) -> SingleWriterDeployment:
    """Validate deployment topology before constructing writable host services.

    Threads inside the one process may be used: ProjectMutationQueue serializes
    them. Multiple processes, replicas or autoscaling are rejected because the
    current queue is process-local, not distributed.
    """
    for name, value in (("replicas", replicas), ("worker_processes", worker_processes)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise SingleWriterDeploymentError(f"{name} must be a positive integer")
    if not isinstance(autoscaling_enabled, bool):
        raise SingleWriterDeploymentError("autoscaling_enabled must be a boolean")
    if replicas != 1 or worker_processes != 1 or autoscaling_enabled:
        raise SingleWriterDeploymentError(
            "unsafe multi-writer topology: require replicas=1, "
            "worker_processes=1 and autoscaling_enabled=False"
        )
    return SingleWriterDeployment(replicas, worker_processes, autoscaling_enabled)
