import pytest

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.storage_composition import register_task_runtime_storage
from core.storage_routing import (
    DataClassification,
    DataLocality,
    StorageDomain,
    StorageOperation,
    StorageRegistry,
    StorageRequest,
    StorageRouteMissing,
    StorageRouteUnavailable,
    StorageRouter,
)


def _task_runtime(tmp_path):
    store = WorkflowRunStore(str(tmp_path / "tasks.sqlite3"))
    return TaskRuntime(store, authorize=lambda actor, action, task_id: True)


def test_task_runtime_adapter_registers_facade_not_raw_sqlite_store(tmp_path):
    runtime = _task_runtime(tmp_path)
    registry = StorageRegistry()
    registration = register_task_runtime_storage(
        registry, runtime, approved=True, healthy=True,
    )

    resolved = StorageRouter(registry).route(StorageRequest(
        StorageDomain.TASK_LIFECYCLE,
        DataClassification.LOCAL_ONLY,
        StorageOperation.READ,
        owner_id="owner-1",
    ))

    assert registration.repository is runtime
    assert resolved.repository is runtime
    assert resolved.repository is not runtime.store
    assert resolved.backend == "sqlite"
    assert resolved.locality is DataLocality.LOCAL
    assert resolved.owner_id == "owner-1"


def test_task_runtime_adapter_defaults_to_not_approved_and_not_healthy(tmp_path):
    runtime = _task_runtime(tmp_path)
    registry = StorageRegistry()
    register_task_runtime_storage(registry, runtime)

    with pytest.raises(StorageRouteUnavailable, match="not_approved"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.TASK_LIFECYCLE,
            DataClassification.LOCAL_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_task_runtime_adapter_does_not_claim_cloud_storage(tmp_path):
    runtime = _task_runtime(tmp_path)
    registry = StorageRegistry()
    register_task_runtime_storage(registry, runtime, approved=True, healthy=True)

    with pytest.raises(StorageRouteMissing):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.TASK_LIFECYCLE,
            DataClassification.CLOUD_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_task_runtime_adapter_exposes_only_supported_facade_operations(tmp_path):
    runtime = _task_runtime(tmp_path)
    registry = StorageRegistry()
    register_task_runtime_storage(registry, runtime, approved=True, healthy=True)

    with pytest.raises(StorageRouteUnavailable, match="lacks_requested_capability"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.TASK_LIFECYCLE,
            DataClassification.LOCAL_ONLY,
            StorageOperation.DELETE,
            owner_id="owner-1",
        ))
