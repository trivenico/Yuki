from __future__ import annotations

import pytest

from automation.encrypted_memory_key_cleanup import (
    EncryptedMemoryKeyCleanupQueue, EncryptedMemoryKeyCleanupWorker,
)
from automation.encrypted_memory_cleanup_service import (
    build_configured_worker, load_worker_factory, run_worker,
)
from automation.task_ownership import TaskOwnerContext


class _Vault:
    def destroy(self, *, key_ref):
        return None


class _StopAfterWait:
    def __init__(self):
        self.waits = 0

    def is_set(self):
        return self.waits >= 1

    def wait(self, seconds):
        assert seconds == 0.25
        self.waits += 1


def _worker(tmp_path):
    queue = EncryptedMemoryKeyCleanupQueue(
        tmp_path / "queue.sqlite", owner=TaskOwnerContext("tenant", "owner"),
        authorize=lambda *args: True,
    )
    return EncryptedMemoryKeyCleanupWorker(
        queue=queue, key_service=_Vault(), actor_id="service", worker_id="worker",
    )


def test_cleanup_service_runs_until_shutdown(tmp_path):
    worker = _worker(tmp_path)
    stop = _StopAfterWait()
    run_worker(worker, poll_interval_seconds=0.25, stop_event=stop)
    assert stop.waits == 1


def test_cleanup_service_rejects_untrusted_factory_syntax():
    with pytest.raises(ValueError):
        load_worker_factory("__import__('os').system:run")


def test_cleanup_service_requires_exact_worker(tmp_path):
    with pytest.raises(TypeError):
        build_configured_worker(lambda: object())
    with pytest.raises(TypeError):
        run_worker(object())
    with pytest.raises(ValueError):
        run_worker(_worker(tmp_path), poll_interval_seconds=0)
