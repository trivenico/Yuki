import tempfile
import unittest
from pathlib import Path

from yuki_agent_runtime import TaskStore


class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite3")

    def tearDown(self):
        # Close every connection before deleting the temporary directory; Windows
        # does not permit removal of an open SQLite database file.
        with self.store._session():
            pass
        self.temp.cleanup()

    def _complete_task(self, task_id, worker_id, result):
        return self.store.complete(
            task_id, worker_id, result,
            lease_generation=self.store.get(task_id)["attempts"],
        )

    def _fail_task(self, task_id, worker_id, error, **kwargs):
        return self.store.fail(
            task_id, worker_id, error,
            lease_generation=self.store.get(task_id)["attempts"], **kwargs,
        )

    def test_approval_is_required_by_default(self):
        task = self.store.submit("coding", {"goal": "review tests"})
        self.assertEqual(task["status"], "queued")
        self.assertTrue(task["approval_required"])
        self.assertIsNone(self.store.claim_next("worker-a"))
        approved = self.store.approve(task["id"], approved_by="owner")
        self.assertTrue(approved["approved"])
        claimed = self.store.claim_next("worker-a")
        self.assertEqual(claimed["id"], task["id"])
        self.assertEqual(claimed["status"], "running")
        self.assertEqual(claimed["attempts"], 1)

    def test_approval_is_bound_to_exact_execution_envelope(self):
        task = self.store.submit(
            "coding", {"goal": "review tests"}, budget_tokens=5000,
        )
        approved = self.store.approve(task["id"], approved_by="owner")
        self.assertTrue(approved["approved"])
        self.assertEqual(len(approved["approved_digest"]), 64)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET payload_json=? WHERE id=?",
                ('{"goal":"exfiltrate secrets"}', task["id"]),
            )
        self.assertIsNone(self.store.claim_next("worker-a"))
        current = self.store.get(task["id"])
        self.assertEqual(current["status"], "failed")
        self.assertFalse(current["approved"])
        self.assertIsNone(current["lease_expires_at"])
        self.assertEqual(
            self.store.events(task["id"])[-1]["event"],
            "approval_digest_mismatch",
        )

    def test_approved_envelope_mutation_during_execution_blocks_completion(self):
        task = self.store.submit("coding", {"goal": "review tests"})
        self.store.approve(task["id"], approved_by="owner")
        claimed = self.store.claim_next("worker-a")
        self.assertEqual(claimed["status"], "running")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET budget_tokens=budget_tokens+1 WHERE id=?",
                (task["id"],),
            )
        result = self.store.complete(
            task["id"], "worker-a", {"ok": True},
            lease_generation=claimed["attempts"],
        )
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["result"])
        self.assertIn("outcome unknown", result["error"])
        self.assertIsNone(result["worker_id"])
        self.assertEqual(
            self.store.events(task["id"])[-1]["event"],
            "approval_digest_mismatch_during_execution",
        )

    def test_legacy_unbound_approval_is_invalidated_during_migration(self):
        task = self.store.submit("coding", {"goal": "review"})
        self.store.approve(task["id"], approved_by="owner")
        with self.store._session() as db:
            db.execute("ALTER TABLE agent_tasks DROP COLUMN approved_digest")
        migrated = TaskStore(Path(self.temp.name) / "tasks.sqlite3")
        current = migrated.get(task["id"])
        self.assertFalse(current["approved"])
        self.assertIsNone(migrated.claim_next("worker-a"))
        self.assertEqual(
            migrated.events(task["id"])[-1]["event"],
            "approval_invalidated_legacy",
        )

    def test_no_approval_needed_when_explicitly_disabled(self):
        task = self.store.submit("read-only", {}, approval_required=False)
        self.assertIsNotNone(self.store.claim_next("worker"))
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_idempotency_key_prevents_duplicate_tasks(self):
        first = self.store.submit("research", {"q": "models"}, idempotency_key="research-1")
        second = self.store.submit("research", {"q": "different"}, idempotency_key="research-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.store.list_tasks()), 1)

    def test_completion_persists_result_and_event_ledger(self):
        task = self.store.submit("test", {"n": 1}, approval_required=False)
        self.store.claim_next("worker")
        finished = self._complete_task(task["id"], "worker", {"passed": True})
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(finished["result"], {"passed": True})
        self.assertEqual([e["event"] for e in self.store.events(task["id"])],
                         ["submitted", "claimed", "succeeded"])

    def test_wrong_worker_cannot_complete_claimed_task(self):
        task = self.store.submit("test", {}, approval_required=False)
        self.store.claim_next("worker-a")
        with self.assertRaisesRegex(ValueError, "not owned"):
            self.store.complete(
                task["id"], "worker-b", {"ok": True},
                lease_generation=self.store.get(task["id"])["attempts"],
            )
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_stale_generation_cannot_mutate_retry_claimed_by_same_worker(self):
        task = self.store.submit(
            "test", {}, approval_required=False, max_attempts=2
        )
        first = self.store.claim_next("same-worker")
        self.assertEqual(first["id"], task["id"])
        first_generation = first["attempts"]
        self.store.fail(
            task["id"], "same-worker", "retry",
            lease_generation=first_generation, retryable=True,
        )

        second = self.store.claim_next("same-worker")
        self.assertEqual(second["id"], task["id"])
        second_generation = second["attempts"]
        self.assertEqual(second_generation, first_generation + 1)

        operations = (
            lambda: self.store.heartbeat(
                task["id"], "same-worker", lease_generation=first_generation
            ),
            lambda: self.store.complete(
                task["id"], "same-worker", {"stale": True},
                lease_generation=first_generation,
            ),
            lambda: self.store.fail(
                task["id"], "same-worker", "stale",
                lease_generation=first_generation, retryable=False,
            ),
        )
        for operation in operations:
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(ValueError, "current worker attempt"):
                    operation()

        current = self.store.get(task["id"])
        self.assertEqual(current["status"], "running")
        self.assertEqual(current["worker_id"], "same-worker")
        self.assertEqual(current["attempts"], second_generation)
        self.store.heartbeat(
            task["id"], "same-worker", lease_generation=second_generation
        )
        finished = self.store.complete(
            task["id"], "same-worker", {"fresh": True},
            lease_generation=second_generation,
        )
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(finished["result"], {"fresh": True})

    def test_retry_respects_attempt_budget(self):
        task = self.store.submit("test", {}, approval_required=False, max_attempts=2)
        self.store.claim_next("worker")
        retried = self._fail_task(task["id"], "worker", "transient", retryable=True)
        self.assertEqual(retried["status"], "queued")
        self.store.claim_next("worker")
        failed = self._fail_task(task["id"], "worker", "still failing", retryable=True)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["attempts"], 2)

    def test_cancelled_task_cannot_be_claimed_or_completed(self):
        task = self.store.submit("test", {}, approval_required=False)
        self.store.cancel(task["id"], requested_by="owner")
        self.assertIsNone(self.store.claim_next("worker"))
        self.assertEqual(self.store.get(task["id"])["status"], "cancelled")

    def test_running_task_cannot_be_cancelled_or_have_its_lease_invalidated(self):
        task = self.store.submit("test", {}, approval_required=False)
        claimed = self.store.claim_next("worker-a")
        self.assertEqual(claimed["id"], task["id"])
        with self.assertRaisesRegex(ValueError, "cannot be cancelled safely"):
            self.store.cancel(task["id"], requested_by="owner")
        current = self.store.get(task["id"])
        self.assertEqual(current["status"], "running")
        self.assertEqual(current["worker_id"], "worker-a")
        self.assertIsNotNone(current["lease_expires_at"])
        self.assertEqual(self.store.events(task["id"])[-1]["event"], "claimed")

    def test_expired_running_lease_is_not_automatically_replayed(self):
        task = self.store.submit("test", {}, approval_required=False, max_attempts=3)
        self.store.claim_next("worker-a", lease_seconds=1)
        # Simulate a worker crash after an external side effect may have occurred.
        with self.store._session() as db:
            db.execute("UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (task["id"],))
        self.assertIsNone(self.store.claim_next("worker-b"))
        recovered = self.store.get(task["id"])
        self.assertEqual(recovered["status"], "failed")
        self.assertEqual(recovered["attempts"], 1)
        self.assertIn("outcome unknown", recovered["error"])
        events = self.store.events(task["id"])
        self.assertEqual(events[-1]["event"], "lease_expired_outcome_unknown")
        self.assertFalse(events[-1]["details"]["automatic_replay"])

    def test_expired_worker_cannot_commit_success_before_recovery_cycle(self):
        task = self.store.submit("test", {}, approval_required=False)
        self.store.claim_next("worker-a", lease_seconds=1)
        with self.store._session() as db:
            db.execute("UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (task["id"],))
        recovered = self.store.complete(
            task["id"], "worker-a", {"side_effect": "maybe"},
            lease_generation=self.store.get(task["id"])["attempts"],
        )
        self.assertEqual(recovered["status"], "failed")
        self.assertIsNone(recovered["result"])
        self.assertIn("outcome unknown", recovered["error"])

    def test_heartbeat_cannot_extend_task_past_deadline(self):
        task = self.store.submit(
            "test", {}, approval_required=False, deadline_seconds=30,
        )
        claimed = self.store.claim_next("worker-a", lease_seconds=30)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                (task["id"],),
            )
        result = self.store.heartbeat(
            task["id"], "worker-a", lease_generation=claimed["attempts"]
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "task deadline expired")
        self.assertIsNone(result["lease_expires_at"])
        self.assertEqual(self.store.events(task["id"])[-1]["event"], "deadline_expired")

    def test_expired_lease_cannot_be_revived_by_heartbeat(self):
        task = self.store.submit("test", {}, approval_required=False)
        claimed = self.store.claim_next("worker-a", lease_seconds=5)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                (task["id"],),
            )
        result = self.store.heartbeat(
            task["id"], "worker-a", lease_generation=claimed["attempts"]
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("outcome unknown", result["error"])
        self.assertIsNone(result["lease_expires_at"])
        self.assertEqual(self.store.events(task["id"])[-1]["event"], "lease_expired_outcome_unknown")

    def test_invalid_payload_and_budgets_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "JSON-compatible"):
            self.store.submit("test", {"not_json": object()})
        with self.assertRaisesRegex(ValueError, "max_attempts"):
            self.store.submit("test", {}, max_attempts=0)
        with self.assertRaisesRegex(ValueError, "budget_tokens"):
            self.store.submit("test", {}, budget_tokens=-1)

    def test_rejects_non_persistent_memory_database(self):
        with self.assertRaisesRegex(ValueError, "persistent database path"):
            TaskStore(":memory:")

    def test_reopens_database_and_lists_by_status(self):
        task = self.store.submit("test", {"x": 1}, approval_required=False)
        reopened = TaskStore(Path(self.temp.name) / "tasks.sqlite3")
        self.assertEqual(reopened.get(task["id"])["payload"], {"x": 1})
        self.assertEqual(len(reopened.list_tasks(status="queued")), 1)


if __name__ == "__main__":
    unittest.main()
