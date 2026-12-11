import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.sandbox_lifecycle import (
    SandboxLifecycleIdentity,
    SandboxSupervisorIdentity,
    create_sandbox_lifecycle,
)
from core.sandbox_lifecycle_store import (
    SandboxLifecycleConflict,
    SandboxLifecycleNotFound,
    SandboxLifecycleStore,
)
from core.sandbox_executor import SandboxExecutionProfile
from core.sandbox_policy import SandboxPolicy


def make_record():
    digest = "a" * 64
    identity = SandboxLifecycleIdentity(
        attempt_id="attempt-store-1", owner_id="owner-store-1",
        spec_id="spec-store-1", manifest_digest="b" * 64,
        image_digest=digest, workspace_digest="c" * 64,
        supervisor=SandboxSupervisorIdentity(
            supervisor_id="host-supervisor", supervisor_version="1.0",
            host_boot_id="12345678-1234-1234-1234-123456789abc",
            signing_key_id="sandbox-key-1",
        ),
    )
    profile = SandboxExecutionProfile(
        spec_id="spec-store-1",
        image="registry.example/yuki@sha256:" + digest,
        policy=SandboxPolicy(), command=("python", "--version"),
        workspace_resolver=lambda _context: "/workspace",
    )
    return create_sandbox_lifecycle(identity, profile, owner_id="owner-store-1")


class SandboxLifecycleStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "sandbox-lifecycle.sqlite3"
        self.store = SandboxLifecycleStore(self.database)
        self.record = make_record()

    def tearDown(self):
        self.temp.cleanup()

    def test_create_is_idempotent_for_exact_identity(self):
        first = self.store.create(self.record)
        second = self.store.create(self.record)
        self.assertEqual(first, second)
        self.assertEqual(first.version, 0)
        self.assertEqual(first.event_count, 1)
        self.assertTrue(self.store.verify_event_chain(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
        ))

    def test_attempt_id_cannot_be_reused_for_another_owner(self):
        self.store.create(self.record)
        other = make_record()
        from dataclasses import replace
        altered_identity = replace(other.identity, owner_id="owner-other")
        altered = replace(other, identity=altered_identity)
        with self.assertRaisesRegex(SandboxLifecycleConflict, "attempt_id_conflict"):
            self.store.create(altered)

    def test_transitions_are_atomic_and_version_fenced(self):
        created = self.store.create(self.record)
        preparing = self.store.transition(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
            expected_version=0, next_state="preparing",
        )
        self.assertEqual(preparing.version, 1)
        self.assertEqual(preparing.record.state, "preparing")
        with self.assertRaisesRegex(SandboxLifecycleConflict, "version_conflict"):
            self.store.transition(
                attempt_id="attempt-store-1", owner_id="owner-store-1",
                expected_version=0, next_state="failed", failure_code="launch_failed",
            )
        self.assertEqual(self.store.get(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
        ), preparing)
        self.assertEqual(created.version, 0)

    def test_runtime_identity_is_persisted_and_immutable(self):
        self.store.create(self.record)
        self.store.transition(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
            expected_version=0, next_state="preparing",
        )
        started = self.store.transition(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
            expected_version=1, next_state="started",
            container_id="d" * 64, process_pid=321,
            process_start_time_ticks=654321,
        )
        self.assertEqual(started.record.process_pid, 321)
        running = self.store.transition(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
            expected_version=2, next_state="running",
        )
        with self.assertRaisesRegex(ValueError, "container_identity_substitution"):
            self.store.transition(
                attempt_id="attempt-store-1", owner_id="owner-store-1",
                expected_version=3, next_state="cancelling",
                container_id="e" * 64,
            )
        self.assertEqual(running.version, 3)

    def test_owner_scoped_reads_do_not_disclose_attempt(self):
        self.store.create(self.record)
        with self.assertRaises(SandboxLifecycleNotFound):
            self.store.get(attempt_id="attempt-store-1", owner_id="other-owner")

    def test_event_chain_detects_tampering(self):
        self.store.create(self.record)
        self.store.transition(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
            expected_version=0, next_state="preparing",
        )
        self.assertTrue(self.store.verify_event_chain(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
        ))
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE sandbox_lifecycle_events SET event_json=? WHERE attempt_id=? AND sequence=2",
                ('{"tampered":true}', "attempt-store-1"),
            )
        self.assertFalse(self.store.verify_event_chain(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
        ))

    def test_event_chain_is_bound_to_current_record_projection(self):
        self.store.create(self.record)
        self.assertTrue(self.store.verify_event_chain(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
        ))
        with sqlite3.connect(self.database) as db:
            raw = db.execute(
                "SELECT record_json FROM sandbox_lifecycle_attempts WHERE attempt_id=?",
                ("attempt-store-1",),
            ).fetchone()[0]
            changed = raw.replace('"state":"requested"', '"state":"failed"')
            digest = hashlib.sha256(changed.encode("utf-8")).hexdigest()
            db.execute(
                "UPDATE sandbox_lifecycle_attempts SET record_json=?, record_digest=? WHERE attempt_id=?",
                (changed, digest, "attempt-store-1"),
            )
        self.assertFalse(self.store.verify_event_chain(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
        ))

    def test_verified_read_fails_closed_when_projection_and_events_diverge(self):
        self.store.create(self.record)
        with sqlite3.connect(self.database) as db:
            raw = db.execute(
                "SELECT record_json FROM sandbox_lifecycle_attempts WHERE attempt_id=?",
                ("attempt-store-1",),
            ).fetchone()[0]
            changed = raw.replace('"state":"requested"', '"state":"failed"')
            digest = hashlib.sha256(changed.encode("utf-8")).hexdigest()
            db.execute(
                "UPDATE sandbox_lifecycle_attempts SET record_json=?, record_digest=? WHERE attempt_id=?",
                (changed, digest, "attempt-store-1"),
            )
        with self.assertRaisesRegex(ValueError, "event_chain_invalid"):
            self.store.get_verified(attempt_id="attempt-store-1", owner_id="owner-store-1")

    def test_recovery_candidates_are_verified_and_flag_prior_boot(self):
        self.store.create(self.record)
        self.store.transition(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
            expected_version=0, next_state="preparing",
        )
        self.store.transition(
            attempt_id="attempt-store-1", owner_id="owner-store-1",
            expected_version=1, next_state="started",
            container_id="d" * 64, process_pid=321,
            process_start_time_ticks=654321,
        )
        candidates = self.store.list_recovery_candidates(
            owner_id="owner-store-1", supervisor_id="host-supervisor",
            current_host_boot_id="abcdefab-cdef-abcd-efab-cdefabcdefab",
        )
        self.assertEqual(len(candidates), 1)
        self.assertTrue(candidates[0].prior_host_boot)
        self.assertEqual(candidates[0].stored.record.state, "started")
        self.assertEqual(candidates[0].stored.record.process_pid, 321)

    def test_recovery_candidates_are_owner_and_supervisor_scoped(self):
        self.store.create(self.record)
        self.assertEqual(self.store.list_recovery_candidates(
            owner_id="other-owner", supervisor_id="host-supervisor",
            current_host_boot_id="12345678-1234-1234-1234-123456789abc",
        ), ())
        self.assertEqual(self.store.list_recovery_candidates(
            owner_id="owner-store-1", supervisor_id="other-supervisor",
            current_host_boot_id="12345678-1234-1234-1234-123456789abc",
        ), ())

    def test_every_connection_uses_full_synchronous_durability(self):
        db = self.store._connect()
        try:
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
