from __future__ import annotations

import multiprocessing
import os
import sqlite3

import pytest

from core.gate_resource_reconciliation_journal import (
    GateResourceJournalError,
    GateResourceReconciliationJournal,
)


def _initialize_journal_in_process(database_path, results):
    try:
        GateResourceReconciliationJournal(database_path=database_path)
        results.put(None)
    except Exception as exc:
        results.put(repr(exc))


def _journal(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    return root, GateResourceReconciliationJournal(
        database_path=str(root / "gate-resources.sqlite3")
    )


def test_journal_persists_intent_and_container_identity_across_instances(tmp_path):
    root, journal = _journal(tmp_path)
    private_dir = str(root / ("yuki-gate-" + "a" * 32))
    intent = journal.begin(
        task_id="task-1", worker_id="worker-1",
        private_directory=private_dir, container_name="yuki-" + "b" * 32,
    )
    journal.mark_directory_ready(intent.execution_id)
    journal.record_container(intent.execution_id, "c" * 64)

    reopened = GateResourceReconciliationJournal(
        database_path=str(root / "gate-resources.sqlite3")
    )
    pending = reopened.pending()
    assert len(pending) == 1
    assert pending[0].execution_id == intent.execution_id
    assert pending[0].container_id == "c" * 64
    assert pending[0].state == "container_created"
    assert os.stat(root / "gate-resources.sqlite3").st_mode & 0o777 == 0o600


def test_journal_requires_ordered_cleanup_before_record_removal(tmp_path):
    _, journal = _journal(tmp_path)
    intent = journal.begin(
        task_id="task-1", worker_id="worker-1",
        private_directory=str(tmp_path / "private" / "gate"),
        container_name="yuki-" + "b" * 32,
    )
    with pytest.raises(GateResourceJournalError):
        journal.complete(intent.execution_id)
    journal.mark_container_absent(intent.execution_id)
    journal.mark_directory_absent(intent.execution_id)
    journal.complete(intent.execution_id)
    assert journal.pending() == []


def test_journal_rejects_container_identity_replacement(tmp_path):
    _, journal = _journal(tmp_path)
    intent = journal.begin(
        task_id="task-1", worker_id="worker-1",
        private_directory=str(tmp_path / "private" / "gate"),
        container_name="yuki-" + "b" * 32,
    )
    journal.mark_directory_ready(intent.execution_id)
    journal.record_container(intent.execution_id, "c" * 64)
    with pytest.raises(GateResourceJournalError):
        journal._transition(
            intent.execution_id, allowed=("container_created",),
            state="container_created", container_id="d" * 64,
        )


@pytest.mark.parametrize("limit", [0, -1, 1001, True])
def test_journal_bounds_pending_limit(tmp_path, limit):
    _, journal = _journal(tmp_path)
    with pytest.raises(ValueError):
        journal.pending(limit=limit)


def test_reconciler_preserves_unknown_create_outcome_without_daemon_id(tmp_path):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)
    directory = root / ("yuki-gate-" + "a" * 32)
    directory.mkdir(mode=0o700)
    intent = journal.begin(
        task_id="task-1", worker_id="worker-1",
        private_directory=str(directory), container_name="yuki-" + "b" * 32,
    )
    journal.mark_directory_ready(intent.execution_id)
    with sqlite3.connect(journal.database_path) as db:
        db.execute(
            "UPDATE gate_resource_intents SET owner_pid=2147483647, owner_start_time='stale' WHERE execution_id=?",
            (intent.execution_id,),
        )
    calls = []

    class Docker:
        def remove_container(self, *, container_id):
            calls.append(container_id)
            raise AssertionError("no daemon ID was recorded")

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    assert reconciler.reconcile_one(intent.execution_id) is False
    assert calls == []
    assert directory.is_dir()
    assert journal.get(intent.execution_id).state == "directory_ready"
    assert len(journal.pending()) == 1


def test_reconciler_retains_intent_when_docker_absence_is_unverified(tmp_path):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)
    directory = root / ("yuki-gate-" + "a" * 32)
    directory.mkdir(mode=0o700)
    intent = journal.begin(
        task_id="task-1", worker_id="worker-1",
        private_directory=str(directory), container_name="yuki-" + "b" * 32,
    )
    journal.mark_directory_ready(intent.execution_id)
    with sqlite3.connect(journal.database_path) as db:
        db.execute("UPDATE gate_resource_intents SET owner_pid=2147483647, owner_start_time='stale' WHERE execution_id=?", (intent.execution_id,))

    class Docker:
        def _remove_generated_name(self, *, container_name):
            return False

        def remove_container(self, *, container_id):
            return False

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    assert reconciler.reconcile_one(intent.execution_id) is False
    assert directory.is_dir()
    assert journal.get(intent.execution_id).state == "directory_ready"


def test_reconciler_never_touches_resources_owned_by_live_process(tmp_path):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)
    directory = root / ("yuki-gate-" + "a" * 32)
    directory.mkdir(mode=0o700)
    intent = journal.begin(
        task_id="task-live", worker_id="worker-live",
        private_directory=str(directory), container_name="yuki-" + "b" * 32,
    )
    journal.mark_directory_ready(intent.execution_id)

    class Docker:
        def _remove_generated_name(self, *, container_name):
            raise AssertionError("live worker resource must not be touched")

        def remove_container(self, *, container_id):
            raise AssertionError("live worker resource must not be touched")

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    assert reconciler.reconcile_one(intent.execution_id) is False
    assert directory.is_dir()
    assert journal.get(intent.execution_id).state == "directory_ready"


def test_reconciler_finishes_journal_delete_after_directory_absence_crash(tmp_path):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)
    intent = journal.begin(
        task_id="task-cleaned", worker_id="worker-old",
        private_directory=str(root / ("yuki-gate-" + "a" * 32)),
        container_name="yuki-" + "b" * 32,
    )
    journal.mark_container_absent(intent.execution_id)
    journal.mark_directory_absent(intent.execution_id)
    with sqlite3.connect(journal.database_path) as db:
        db.execute(
            "UPDATE gate_resource_intents SET owner_pid=2147483647, owner_start_time='stale' WHERE execution_id=?",
            (intent.execution_id,),
        )

    class Docker:
        def _remove_generated_name(self, *, container_name):
            raise AssertionError("container cleanup was already durably confirmed")

        def remove_container(self, *, container_id):
            raise AssertionError("container cleanup was already durably confirmed")

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    assert [row.execution_id for row in journal.pending()] == [intent.execution_id]
    assert reconciler.reconcile_pending() == (intent.execution_id,)
    assert journal.pending() == []



def test_reconciler_preserves_directory_after_ambiguous_intent_crash(tmp_path):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)
    directory = root / ("yuki-gate-" + "a" * 32)
    directory.mkdir(mode=0o700)
    intent = journal.begin(
        task_id="task-collision", worker_id="worker-old",
        private_directory=str(directory), container_name="yuki-" + "b" * 32,
    )
    with sqlite3.connect(journal.database_path) as db:
        db.execute(
            "UPDATE gate_resource_intents SET owner_pid=2147483647, owner_start_time='stale' WHERE execution_id=?",
            (intent.execution_id,),
        )

    class Docker:
        def _remove_generated_name(self, *, container_name):
            raise AssertionError("Docker create was never attempted for an intent-only row")

        def remove_container(self, *, container_id):
            raise AssertionError("Docker create was never attempted for an intent-only row")

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    assert reconciler.reconcile_one(intent.execution_id) is False
    assert directory.is_dir()
    assert journal.get(intent.execution_id).state == "intent"


def test_reconciler_fails_closed_when_owner_procfs_identity_is_inaccessible(tmp_path, monkeypatch):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)
    intent = journal.begin(
        task_id="task-procfs", worker_id="worker-old",
        private_directory=str(root / ("yuki-gate-" + "a" * 32)),
        container_name="yuki-" + "b" * 32,
    )

    class Docker:
        def _remove_generated_name(self, *, container_name):
            raise AssertionError("unknown owner liveness must not touch Docker")

        def remove_container(self, *, container_id):
            raise AssertionError("unknown owner liveness must not touch Docker")

    def inaccessible(_pid):
        raise GateResourceJournalError("procfs identity is inaccessible")

    monkeypatch.setattr(
        GateResourceReconciliationJournal, "_process_start_time",
        staticmethod(inaccessible),
    )
    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    with pytest.raises(GateResourceJournalError):
        reconciler.reconcile_one(intent.execution_id)
    assert journal.get(intent.execution_id).state == "intent"



def test_reconciliation_lock_rejects_concurrent_operator(tmp_path):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)

    class Docker:
        def _remove_generated_name(self, *, container_name):
            return False

        def remove_container(self, *, container_id):
            return False

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    with reconciler._reconciliation_lock():
        with pytest.raises(GateResourceJournalError, match="another operator"):
            with reconciler._reconciliation_lock():
                pass


def test_reconciliation_lock_rejects_symlink_lock_path(tmp_path):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)
    target = root / "target"
    target.write_text("not a lock")
    (root / ".gate-resource-reconciliation.lock").symlink_to(target)

    class Docker:
        def _remove_generated_name(self, *, container_name):
            return False

        def remove_container(self, *, container_id):
            return False

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    with pytest.raises(GateResourceJournalError):
        with reconciler._reconciliation_lock():
            pass



def test_concurrent_startup_serializes_additive_schema_migration(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    database_path = root / "gate-resources.sqlite3"

    # Model a database created by the previous schema, before process-owner
    # identity columns were introduced.
    with sqlite3.connect(database_path) as db:
        db.execute("""
            CREATE TABLE gate_resource_intents (
                execution_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                worker_id TEXT NOT NULL,
                private_directory TEXT NOT NULL,
                container_name TEXT NOT NULL UNIQUE,
                container_id TEXT UNIQUE,
                state TEXT NOT NULL CHECK(state IN (
                    'intent', 'directory_ready', 'container_created',
                    'container_absent', 'directory_absent'
                )),
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
        """)

    # Spawn independent interpreters to exercise SQLite cross-process locking.
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    processes = [
        context.Process(target=_initialize_journal_in_process, args=(str(database_path), results))
        for _ in range(8)
    ]
    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=20)
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
                pytest.fail("journal initializer process timed out")
            assert process.exitcode == 0
        errors = [results.get(timeout=2) for _ in processes]
        assert errors == [None] * len(processes)
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        results.close()
        results.join_thread()
    with sqlite3.connect(database_path) as db:
        columns = {
            row[1] for row in db.execute(
                "PRAGMA table_info(gate_resource_intents)"
            )
        }
    assert {"owner_pid", "owner_start_time"} <= columns



def test_reconciliation_lock_closes_descriptor_when_validation_fails(tmp_path, monkeypatch):
    import core.gate_resource_reconciliation_journal as journal_module
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)

    class Docker:
        def _remove_generated_name(self, *, container_name):
            return True

        def remove_container(self, *, container_id):
            return True

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )
    original_open = os.open
    original_fstat = os.fstat
    opened = []

    def tracking_open(*args, **kwargs):
        descriptor = original_open(*args, **kwargs)
        opened.append(descriptor)
        return descriptor

    def failing_fstat(_descriptor):
        raise OSError("simulated descriptor validation failure")

    monkeypatch.setattr(journal_module.os, "open", tracking_open)
    monkeypatch.setattr(journal_module.os, "fstat", failing_fstat)

    with pytest.raises(GateResourceJournalError):
        with reconciler._reconciliation_lock():
            pass

    assert len(opened) == 1
    with pytest.raises(OSError):
        original_fstat(opened[0])



def test_reconciler_removes_exact_container_id_after_worker_process_death(tmp_path):
    from core.gate_resource_reconciliation_journal import GateResourceReconciler

    root, journal = _journal(tmp_path)
    directory = root / ("yuki-gate-" + "a" * 32)
    directory.mkdir(mode=0o700)
    intent = journal.begin(
        task_id="task-started", worker_id="worker-dead",
        private_directory=str(directory), container_name="yuki-" + "b" * 32,
    )
    journal.mark_directory_ready(intent.execution_id)
    container_id = "c" * 64
    journal.record_container(intent.execution_id, container_id)
    with sqlite3.connect(journal.database_path) as db:
        db.execute(
            "UPDATE gate_resource_intents SET owner_pid=2147483647, owner_start_time='stale' WHERE execution_id=?",
            (intent.execution_id,),
        )

    calls = []

    class Docker:
        def remove_container(self, *, container_id):
            calls.append(container_id)
            return True

    reconciler = GateResourceReconciler(
        journal=journal, docker_client=Docker(),
        private_directory_root=str(root),
    )

    assert reconciler.reconcile_one(intent.execution_id) is True
    assert calls == [container_id]
    assert not directory.exists()
    assert journal.pending() == []
