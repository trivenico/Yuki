from __future__ import annotations

import sqlite3
import pytest

from automation.task_ownership import TaskOwnerContext\nfrom automation.encrypted_tenant_agent_memory import EncryptedMemoryCleanupRequired
from automation.encrypted_memory_key_cleanup import (
    EncryptedMemoryKeyCleanupQueue, EncryptedMemoryKeyCleanupWorker,
    KeyCleanupQueueError,
)


class FakeVault:
    def __init__(self):
        self.destroyed=set()
        self.fail=True

    def destroy(self, *, key_ref):
        if self.fail:
            raise RuntimeError("provider details must not be persisted")
        self.destroyed.add(key_ref)


def make_queue(path, authorize=lambda *args: True):
    return EncryptedMemoryKeyCleanupQueue(
        path, owner=TaskOwnerContext("tenant-a","owner-a"), authorize=authorize
    )


def test_cleanup_queue_durable_retry_and_immutable_receipt(tmp_path):
    path=tmp_path/"cleanup.sqlite"
    queue=make_queue(path)
    item=queue.enqueue(actor_id="host",task_id="task-1",
                       key_ref="kms-record-key-1",reason="append_rollback")
    vault=FakeVault()
    worker=EncryptedMemoryKeyCleanupWorker(
        queue=queue,key_service=vault,actor_id="cleanup-service",worker_id="worker-1"
    )
    assert worker.run_once() is True
    failed=queue.list_items(actor_id="auditor")[0]
    assert failed.status=="pending" and failed.attempts==1
    assert worker.run_once() is False  # bounded exponential retry delay
    vault.fail=False
    with sqlite3.connect(path) as db:
        db.execute("UPDATE memory_key_cleanup_items SET next_attempt_at='2000-01-01T00:00:00+00:00'")
    assert worker.run_once() is True
    completed=queue.list_items(actor_id="auditor")[0]
    assert completed.status=="completed" and completed.attempts==2
    assert vault.destroyed=={"kms-record-key-1"}
    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE memory_key_cleanup_attempts SET detail_code='tampered'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE memory_key_cleanup_items SET task_id='other-task' WHERE item_id=?",
                       (item.item_id,))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM memory_key_cleanup_items WHERE item_id=?", (item.item_id,))


def test_cleanup_queue_idempotent_enqueue_and_scope_binding(tmp_path):
    queue=make_queue(tmp_path/"cleanup.sqlite")
    first=queue.enqueue(actor_id="host",task_id="task-1",key_ref="key-1",reason="append_rollback")
    replay=queue.enqueue(actor_id="host",task_id="task-1",key_ref="key-1",reason="append_rollback")
    assert first.item_id==replay.item_id
    with pytest.raises(KeyCleanupQueueError,match="another task"):
        queue.enqueue(actor_id="host",task_id="task-2",key_ref="key-1",reason="append_rollback")


def test_cleanup_queue_authorization_fails_closed(tmp_path):
    queue=make_queue(tmp_path/"cleanup.sqlite",authorize=lambda *args: False)
    with pytest.raises(PermissionError):
        queue.enqueue(actor_id="host",task_id="task-1",key_ref="key-1",reason="append_rollback")


def test_cleanup_worker_reclaims_expired_lease_and_destroy_is_idempotent(tmp_path):
    path=tmp_path/"cleanup.sqlite"
    queue=make_queue(path)
    queue.enqueue(actor_id="host",task_id="task-1",key_ref="key-1",reason="append_rollback")
    first=queue.claim(actor_id="service",worker_id="worker-a",lease_seconds=5)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE memory_key_cleanup_items SET lease_expires_at='2000-01-01T00:00:00+00:00'")
    second=queue.claim(actor_id="service",worker_id="worker-b",lease_seconds=30)
    assert first.item_id==second.item_id
    with pytest.raises(KeyCleanupQueueError,match="lease lost"):
        queue.complete(actor_id="service",item_id=first.item_id,worker_id="worker-a")
    vault=FakeVault()
    vault.fail=False
    worker=EncryptedMemoryKeyCleanupWorker(queue=queue,key_service=vault,
                                           actor_id="service",worker_id="worker-b")
    vault.destroyed.add("key-1")  # provider already revoked before prior worker crashed
    assert worker.run_once() is False
    queue.complete(actor_id="service",item_id=second.item_id,worker_id="worker-b")
    assert queue.list_items(actor_id="auditor")[0].status=="completed"



def test_cleanup_queue_accepts_only_typed_task_bound_incidents(tmp_path):
    queue=make_queue(tmp_path/"cleanup.sqlite")
    error=EncryptedMemoryCleanupRequired("orphan-key","task-7")
    item=queue.enqueue_incident(actor_id="host",error=error,reason="append_rollback")
    assert item.task_id=="task-7" and item.key_ref=="orphan-key"
    with pytest.raises(KeyCleanupQueueError,match="task-bound"):
        queue.enqueue_incident(actor_id="host",
            error=EncryptedMemoryCleanupRequired("missing-task"),reason="append_rollback")
