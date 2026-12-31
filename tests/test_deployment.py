import pytest

from pawn_storage.deployment import (
    SingleWriterDeploymentError,
    validate_single_writer_deployment,
)


def test_single_writer_deployment_accepts_one_process_and_allows_threads():
    result = validate_single_writer_deployment(
        replicas=1, worker_processes=1, autoscaling_enabled=False
    )
    assert result.replicas == 1
    assert result.worker_processes == 1
    assert result.autoscaling_enabled is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"replicas": 2, "worker_processes": 1},
        {"replicas": 1, "worker_processes": 2},
        {"replicas": 1, "worker_processes": 1, "autoscaling_enabled": True},
    ],
)
def test_single_writer_deployment_rejects_multiple_writer_topologies(kwargs):
    with pytest.raises(SingleWriterDeploymentError, match="unsafe multi-writer"):
        validate_single_writer_deployment(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"replicas": 0, "worker_processes": 1},
        {"replicas": True, "worker_processes": 1},
        {"replicas": 1, "worker_processes": 0},
        {"replicas": 1, "worker_processes": False},
        {"replicas": 1, "worker_processes": 1, "autoscaling_enabled": 1},
    ],
)
def test_single_writer_deployment_rejects_invalid_configuration(kwargs):
    with pytest.raises(SingleWriterDeploymentError):
        validate_single_writer_deployment(**kwargs)
