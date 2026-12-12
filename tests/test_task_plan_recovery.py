import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from core.task_plan_recovery import TaskPlanRecoveryService
from core.task_orchestrator import TaskOrchestrator
from yuki_agent_runtime import TaskStore


class TaskPlanRecoveryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite3")
        self.plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []}]}
        self.task = self.store.submit(
            "agent", {"task_plan": self.plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        initial = self.store.initialize_task_plan(self.task["id"], "worker-a", self.plan)
        checkpoint = dict(initial["checkpoint"])
        checkpoint["pending_step_id"] = "publish"
        self.pending = self.store.save_checkpoint(
            self.task["id"], "worker-a", checkpoint,
            expected_version=initial["version"],
        )

    def tearDown(self):
        self.temp.cleanup()

    def _completed_checkpoint_for_resume_validation(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "first", "title": "First", "depends_on": []},
            {"id": "second", "title": "Second", "depends_on": []},
        ]}
        task = self.store.submit("agent", {"task_plan": plan}, approval_required=False)
        self.store.claim_next("resume-validation-worker")
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"first": lambda **_: {"status": "completed", "value": 1},
                      "second": lambda **_: {"status": "completed", "value": 2}},
            max_steps_per_run=1,
        )
        outcome = runner.run(task["id"], "resume-validation-worker", plan)
        self.assertEqual(outcome["status"], "yielded")
        return plan, task["id"], runner

    def _rewrite_resume_checkpoint(self, task_id, mutate):
        current = self.store.get_checkpoint(task_id, "resume-validation-worker")
        checkpoint = json.loads(json.dumps(current["checkpoint"]))
        mutate(checkpoint["working_state"])
        return self.store.save_checkpoint(
            task_id, "resume-validation-worker", checkpoint,
            expected_version=current["version"],
        )

    def test_recovery_service_can_be_constructed_unavailable(self):
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: True,
            verify_outcome=lambda **_: {
                "verified": True,
                "resolution": "confirmed_not_executed",
            },
            available=False,
        )
        with self.assertRaisesRegex(RuntimeError, "service is unavailable"):
            service.resolve(
                self.task["id"], "worker-a", self.plan, "publish",
                actor_id="operator-startup",
                expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="startup-fence",
            )
        service.set_available(True)

    def test_recovery_service_rejects_resolution_while_host_unavailable(self):
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: True,
            verify_outcome=lambda **_: {
                "verified": True,
                "resolution": "confirmed_not_executed",
            },
        )
        service.set_available(False)
        with self.assertRaisesRegex(RuntimeError, "service is unavailable"):
            service.resolve(
                self.task["id"], "worker-a", self.plan, "publish",
                actor_id="operator", expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="incident-123",
            )
        service.set_available(True)
        resolved = service.resolve(
            self.task["id"], "worker-a", self.plan, "publish",
            actor_id="operator", expected_version=self.pending["version"],
            resolution="confirmed_not_executed",
            resolution_reference="incident-123",
        )
        self.assertEqual(resolved["task_id"], self.task["id"])
        self.assertEqual(resolved["version"], self.pending["version"] + 1)

    def test_resume_rejects_completed_step_without_result_before_dispatch(self):
        plan, task_id, _ = self._completed_checkpoint_for_resume_validation()
        self._rewrite_resume_checkpoint(
            task_id, lambda state: state["task_plan_step_results"].clear(),
        )
        dispatched = []
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"first": lambda **_: dispatched.append("first"),
                      "second": lambda **_: dispatched.append("second")},
        )
        with self.assertRaisesRegex(ValueError, "IDs and result records disagree"):
            runner.run(task_id, "resume-validation-worker", plan)
        self.assertEqual(dispatched, [])

    def test_resume_rejects_orphan_result_before_dispatch(self):
        plan, task_id, _ = self._completed_checkpoint_for_resume_validation()
        def add_orphan(state):
            state["task_plan_step_results"]["orphan"] = dict(
                state["task_plan_step_results"]["first"]
            )
        self._rewrite_resume_checkpoint(task_id, add_orphan)
        dispatched = []
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"first": lambda **_: dispatched.append("first"),
                      "second": lambda **_: dispatched.append("second")},
        )
        with self.assertRaisesRegex(ValueError, "IDs and result records disagree"):
            runner.run(task_id, "resume-validation-worker", plan)
        self.assertEqual(dispatched, [])

    def test_resume_rejects_unknown_completed_step_before_dispatch(self):
        plan, task_id, _ = self._completed_checkpoint_for_resume_validation()
        def replace_progress(state):
            state["task_plan_completed_step_ids"] = ["unknown"]
            state["task_plan_step_results"]["unknown"] = state["task_plan_step_results"].pop("first")
        self._rewrite_resume_checkpoint(task_id, replace_progress)
        dispatched = []
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"first": lambda **_: dispatched.append("first"),
                      "second": lambda **_: dispatched.append("second")},
        )
        with self.assertRaises((ValueError, KeyError)):
            runner.run(task_id, "resume-validation-worker", plan)
        self.assertEqual(dispatched, [])

    def _fully_completed_task_plan(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "first", "title": "First", "depends_on": []},
            {"id": "second", "title": "Second", "depends_on": []},
        ]}
        task = self.store.submit("agent", {"task_plan": plan}, approval_required=False)
        self.store.claim_next("terminal-validation-worker")
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"first": lambda **_: {"status": "completed", "value": 1},
                      "second": lambda **_: {"status": "completed", "value": 2}},
        )
        outcome = runner.run(task["id"], "terminal-validation-worker", plan)
        self.assertEqual(outcome["status"], "completed")
        terminal_result = {
            "status": "completed",
            "task_plan_completed_step_ids": outcome["completed_step_ids"],
            "task_plan_step_results": outcome["step_result_records"],
            "task_plan_step_result_records_omitted": outcome["step_result_records_omitted"],
        }
        return plan, task["id"], terminal_result

    def test_terminal_completion_rejects_dependency_inconsistent_checkpoint_order(self):
        plan, task_id, terminal_result = self._fully_completed_task_plan()
        current = self.store.get_checkpoint(task_id, "terminal-validation-worker")
        checkpoint = json.loads(json.dumps(current["checkpoint"]))
        checkpoint["working_state"]["task_plan_completed_step_ids"] = ["second", "first"]
        updated = self.store.save_checkpoint(
            task_id, "terminal-validation-worker", checkpoint,
            expected_version=current["version"],
        )
        self.assertGreater(updated["version"], current["version"])
        with self.assertRaisesRegex(ValueError, "dependency-inconsistent"):
            self.store.complete(task_id, "terminal-validation-worker", terminal_result)
        self.assertEqual(self.store.get(task_id)["status"], "running")

    def test_terminal_completion_rejects_reordered_result_progress(self):
        plan, task_id, terminal_result = self._fully_completed_task_plan()
        terminal_result["task_plan_completed_step_ids"] = ["second", "first"]
        with self.assertRaisesRegex(ValueError, "completed checkpoint order"):
            self.store.complete(task_id, "terminal-validation-worker", terminal_result)
        self.assertEqual(self.store.get(task_id)["status"], "running")

    def test_completion_rechecks_lease_after_waiting_for_write_lock(self):
        task = self.store.submit(
            "agent", {"goal": "lease boundary"}, approval_required=False,
        )
        claimed = self.store.claim_next("lease-boundary-worker", lease_seconds=1)
        self.assertEqual(claimed["id"], task["id"])

        blocker = self.store._connect()
        blocker.execute("BEGIN IMMEDIATE")
        started = threading.Event()
        finished = threading.Event()
        outcome = []

        def complete():
            started.set()
            try:
                outcome.append(self.store.complete(
                    task["id"], "lease-boundary-worker", {"status": "completed"},
                ))
            except Exception as exc:
                outcome.append(exc)
            finally:
                finished.set()

        worker = threading.Thread(target=complete)
        worker.start()
        self.assertTrue(started.wait(timeout=1))
        time.sleep(1.1)
        blocker.rollback()
        blocker.close()
        self.assertTrue(finished.wait(timeout=5))
        worker.join(timeout=1)

        self.assertEqual(len(outcome), 1)
        self.assertIsInstance(outcome[0], ValueError)
        self.assertIn("lease has expired", str(outcome[0]))
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_checkpoint_rejects_boolean_schema_version(self):
        checkpoint = {
            "schema_version": True, "completed_step_ids": [],
            "pending_step_id": None, "working_state": {},
        }
        with self.assertRaisesRegex(ValueError, "checkpoint schema"):
            self.store._validate_checkpoint(checkpoint)

    def test_checkpoint_rejects_malformed_task_plan_digest(self):
        checkpoint = {
            "schema_version": 1, "completed_step_ids": [],
            "pending_step_id": None,
            "working_state": {"task_plan_digest": "not-a-sha256"},
        }
        with self.assertRaisesRegex(ValueError, "task-plan identity digest"):
            self.store._validate_checkpoint(checkpoint)

    def test_checkpoint_rejects_task_plan_progress_without_identity(self):
        checkpoint = {
            "schema_version": 1, "completed_step_ids": [],
            "pending_step_id": None,
            "working_state": {"task_plan_completed_step_ids": ["publish"]},
        }
        with self.assertRaisesRegex(ValueError, "missing its immutable identity"):
            self.store._validate_checkpoint(checkpoint)

    def test_checkpoint_rejects_dispatch_capability_without_pending_step(self):
        checkpoint = {
            "schema_version": 1, "completed_step_ids": [],
            "pending_step_id": None,
            "working_state": {
                "task_plan_dispatch_nonce_sha256": "a" * 64,
            },
        }
        with self.assertRaisesRegex(ValueError, "dispatch capability digest"):
            self.store._validate_checkpoint(checkpoint)

    def test_checkpoint_rejects_duplicate_task_plan_progress_ids(self):
        checkpoint = {
            "schema_version": 1, "completed_step_ids": [],
            "pending_step_id": None,
            "working_state": {
                "task_plan_digest": "a" * 64,
                "task_plan_schema_version": 1,
                "task_plan_completed_step_ids": ["publish", "publish"],
            },
        }
        with self.assertRaisesRegex(ValueError, "completed step IDs"):
            self.store._validate_checkpoint(checkpoint)

    def test_store_rejects_initialization_with_plan_different_from_submission(self):
        alternate = {"schema_version": 1, "steps": [
            {"id": "delete", "title": "Delete", "depends_on": []}]}
        with self.assertRaisesRegex(ValueError, "does not match the submitted task plan"):
            self.store.initialize_task_plan(self.task["id"], "worker-a", alternate)
        self.assertIsNone(self.store.get_checkpoint(self.task["id"], "worker-a"))

    def test_store_rejects_plan_initialization_for_task_without_submitted_plan(self):
        generic = self.store.submit(
            "agent", {"goal": "ordinary task"}, approval_required=False,
        )
        self.store.claim_next("worker-generic")
        with self.assertRaisesRegex(ValueError, "submitted task has no task plan"):
            self.store.initialize_task_plan(
                generic["id"], "worker-generic", self.plan,
            )
        self.assertIsNone(self.store.get_checkpoint(generic["id"], "worker-generic"))

    def test_owner_task_read_does_not_select_unbounded_payload_or_result(self):
        task = self.store.submit(
            "agent", {"goal": "small"}, approval_required=False,
            owner_id="owner-read", session_id="session-read",
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET payload_json=?,result_json=? WHERE id=?",
                ('"' + ("p" * 65_537) + '"', '"' + ("r" * 16_385) + '"', task["id"]),
            )

        record = self.store.get_for_owner(
            task["id"], owner_id="owner-read", session_id="session-read",
        )
        self.assertIsNone(record["payload"])
        self.assertIsNone(record["result"])
        self.assertEqual(record["payload_bytes"], 65_539)
        self.assertEqual(record["result_bytes"], 16_387)
        self.assertNotIn("payload_json", record)
        self.assertNotIn("result_json", record)
        listed = self.store.list_tasks_for_owner(
            owner_id="owner-read", session_id="session-read",
        )
        self.assertEqual(len(listed), 1)
        self.assertIsNone(listed[0]["payload"])
        self.assertIsNone(listed[0]["result"])

    def test_owner_event_history_projects_only_bounded_audit_fields(self):
        task = self.store.submit(
            "agent", {"goal": "safe"}, approval_required=False,
            owner_id="owner-a", session_id="session-a",
        )
        with self.store._session() as db:
            self.store._event(db, task["id"], "task_plan_recovery_claimed", {
                "actor_id": "operator-7",
                "resolution_reference": "incident-42",
                "step_id": "publish",
                "plan_digest": "a" * 64,
                "checkpoint_version": 3,
                "worker_id": "private-worker",
                "owner_hash": "private-owner-hash",
                "session_hash": "private-session-hash",
                "step_result": {"secret": "must-not-leak"},
                "tool_arguments": {"token": "must-not-leak"},
            })
            self.store._event(db, task["id"], "oversized", {"padding": "x" * 5000})
        events = self.store.events_for_owner(
            task["id"], owner_id="owner-a", session_id="session-a",
        )
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["details"], {
            "actor_id": "operator-7",
            "resolution_reference": "incident-42",
            "step_id": "publish",
            "plan_digest": "a" * 64,
            "checkpoint_version": 3,
        })
        self.assertEqual(events[1]["details"], {"details_omitted": True})
        self.assertIsNone(self.store.events_for_owner(
            task["id"], owner_id="owner-b", session_id="session-a",
        ))

    def test_requires_authorization_before_verifying_or_resolving(self):
        calls = []
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: calls.append("authorize") or False,
            verify_outcome=lambda **_: calls.append("verify") or {
                "verified": True, "resolution": "confirmed_not_executed"
            },
        )
        with self.assertRaises(PermissionError):
            service.resolve(
                self.task["id"], "worker-a", self.plan, "publish",
                actor_id="operator-1",
                expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="incident-1",
            )
        self.assertEqual(calls, ["authorize"])
        current = self.store.get_checkpoint(self.task["id"], "worker-a")
        self.assertEqual(current["checkpoint"]["pending_step_id"], "publish")

    def test_stale_worker_is_rejected_before_authorization_or_verification(self):
        calls = []
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: calls.append("authorize") or True,
            verify_outcome=lambda **_: calls.append("verify") or {
                "verified": True, "resolution": "confirmed_not_executed"
            },
        )
        with self.assertRaisesRegex(ValueError, "not owned"):
            service.resolve(
                self.task["id"], "worker-stale", self.plan, "publish",
                actor_id="operator-1",
                expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="incident-stale",
            )
        self.assertEqual(calls, [])

    def test_requires_verified_matching_outcome(self):
        authorized_actors = []
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **kwargs: authorized_actors.append(kwargs["actor_id"]) or True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_completed",
                "step_result": {"status": "completed"},
            },
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            service.resolve(
                self.task["id"], "worker-a", self.plan, "publish",
                actor_id="operator-1",
                expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="incident-2",
            )

    def test_expired_worker_lease_can_be_claimed_for_recovery_without_attempt(self):
        task = self.store.get(self.task["id"])
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        claimed = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker",
            expected_version=self.pending["version"],
            step_id="publish", actor_id="operator-lease", lease_seconds=120,
        )
        self.assertEqual(claimed["status"], "running")
        self.assertTrue(claimed["worker_id"].startswith("recovery-worker:"))
        self.assertEqual(claimed["attempts"], task["attempts"])
        claim_event = self.store.events(self.task["id"])[-1]
        self.assertEqual(claim_event["event"], "task_plan_recovery_claimed")
        self.assertEqual(claim_event["details"]["actor_id"], "operator-lease")
        self.assertEqual(claim_event["details"]["checkpoint_version"], self.pending["version"])
        self.assertEqual(claim_event["details"]["step_id"], "publish")

    def test_timezone_naive_future_lease_is_eligible_for_operator_recovery(self):
        task = self.store.get(self.task["id"])
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2099-01-01T00:00:00", self.task["id"]),
            )
        claimed = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker",
            expected_version=self.pending["version"],
            step_id="publish", actor_id="operator-naive-lease", lease_seconds=120,
        )
        self.assertEqual(claimed["status"], "running")
        self.assertTrue(claimed["worker_id"].startswith("recovery-worker:"))
        self.assertEqual(claimed["attempts"], task["attempts"])
        self.assertEqual(
            self.store.events(self.task["id"])[-1]["event"],
            "task_plan_recovery_claimed",
        )

    def test_recovery_resolution_releases_lease_and_requeues_task(self):
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        claimed = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker",
            expected_version=self.pending["version"],
            step_id="publish", actor_id="operator-lease",
        )
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_not_executed",
            },
        )
        resolved = service.resolve(
            self.task["id"], claimed["worker_id"], self.plan, "publish",
            actor_id="operator-2", expected_version=self.pending["version"],
            resolution="confirmed_not_executed", resolution_reference="incident-lease-expiry",
        )
        current = self.store.get(self.task["id"])
        self.assertEqual(current["status"], "queued")
        self.assertIsNone(current["worker_id"])
        self.assertIsNone(current["lease_expires_at"])
        self.assertIsNone(resolved["checkpoint"]["pending_step_id"])
        self.assertEqual(self.store.claim_next("worker-next")["id"], self.task["id"])

    def test_confirmed_completed_recovery_survives_resume_and_terminal_result(self):
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        self.assertIsNone(self.store.claim_next("ordinary-worker"))
        recovery_claim = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker",
            expected_version=self.pending["version"], step_id="publish",
            actor_id="operator-reviewer",
        )
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: True,
            verify_outcome=lambda **_: {
                "verified": True,
                "resolution": "confirmed_completed",
                "step_result": {"external_receipt": "receipt-123", "status": "published"},
            },
        )
        resolved = service.resolve(
            self.task["id"], recovery_claim["worker_id"], self.plan, "publish",
            actor_id="operator-reviewer", expected_version=self.pending["version"],
            resolution="confirmed_completed", resolution_reference="incident-confirmed-publish",
        )
        self.assertIsNone(resolved["checkpoint"]["pending_step_id"])
        queued = self.store.get(self.task["id"])
        self.assertEqual(queued["status"], "queued")

        resumed = self.store.claim_next("resume-worker")
        self.assertEqual(resumed["id"], self.task["id"])
        dispatched = []
        orchestrator = TaskOrchestrator(
            task_store=self.store,
            handlers={"publish": lambda **_: dispatched.append("publish")},
        )
        outcome = orchestrator.run(self.task["id"], "resume-worker", self.plan)
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(outcome["completed_step_ids"], ["publish"])
        self.assertEqual(dispatched, [])

        terminal_result = {
            "status": "completed",
            "task_plan_completed_step_ids": outcome["completed_step_ids"],
            "task_plan_step_results": outcome["step_result_records"],
            "task_plan_step_result_records_omitted": outcome["step_result_records_omitted"],
        }
        with self.store._session() as db:
            audit_row = db.execute(
                "SELECT details_json FROM agent_task_events WHERE task_id=? "
                "AND event='task_plan_step_recovery_completed'",
                (self.task["id"],),
            ).fetchone()
            original_audit = audit_row["details_json"]
            tampered_audit = json.loads(original_audit)
            tampered_audit["result_sha256"] = "0" * 64
            db.execute(
                "UPDATE agent_task_events SET details_json=? WHERE task_id=? "
                "AND event='task_plan_step_recovery_completed'",
                (json.dumps(tampered_audit, sort_keys=True, separators=(",", ":")),
                 self.task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "does not match its durable recovery audit event"):
            self.store.complete(self.task["id"], "resume-worker", terminal_result)
        self.assertEqual(self.store.get(self.task["id"])["status"], "running")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET details_json=? WHERE task_id=? "
                "AND event='task_plan_step_recovery_completed'",
                (original_audit, self.task["id"]),
            )

        with self.store._session() as db:
            unexpected_audit = json.loads(original_audit)
            unexpected_audit["step_id"] = "unexpected-step"
            db.execute(
                "INSERT INTO agent_task_events(task_id,at,event,details_json) "
                "VALUES(?,?,?,?)",
                (self.task["id"], "2026-01-01T00:00:00+00:00",
                 "task_plan_step_recovery_completed",
                 json.dumps(unexpected_audit, sort_keys=True, separators=(",", ":"))),
            )
        with self.assertRaisesRegex(ValueError, "does not exactly cover recovered results"):
            self.store.complete(self.task["id"], "resume-worker", terminal_result)
        self.assertEqual(self.store.get(self.task["id"])["status"], "running")
        with self.store._session() as db:
            db.execute(
                "DELETE FROM agent_task_events WHERE task_id=? AND event=? "
                "AND json_extract(details_json, '$.step_id')=?",
                (self.task["id"], "task_plan_step_recovery_completed", "unexpected-step"),
            )

        self.store.complete(self.task["id"], "resume-worker", terminal_result)
        retrieved = self.store.get(self.task["id"])
        self.assertEqual(retrieved["status"], "succeeded")
        durable_record = retrieved["result"]["task_plan_step_results"]["publish"]
        self.assertEqual(durable_record["provenance"]["origin"], "operator_recovery")
        self.assertEqual(durable_record["provenance"]["actor_id"], "operator-reviewer")
        self.assertEqual(
            durable_record["provenance"]["resolution_reference"],
            "incident-confirmed-publish",
        )
        self.assertEqual(durable_record["result"]["external_receipt"], "receipt-123")

    def test_expired_pending_plan_step_is_quarantined_from_normal_claims(self):
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )

        self.assertIsNone(self.store.claim_next("ordinary-worker"))
        current = self.store.get(self.task["id"])
        self.assertEqual(current["status"], "failed")
        self.assertEqual(current["attempts"], 1)
        self.assertIsNone(current["worker_id"])
        self.assertEqual(
            self.store.events(self.task["id"])[-1]["event"],
            "task_plan_step_worker_lease_expired",
        )

        # The dedicated recovery claim remains available and does not consume
        # another normal execution attempt.
        claimed = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker",
            expected_version=self.pending["version"], step_id="publish", actor_id="operator-lease",
        )
        self.assertEqual(claimed["status"], "running")
        self.assertEqual(claimed["attempts"], 1)

    def test_retryable_worker_failure_cannot_requeue_pending_plan_dispatch(self):
        failed = self.store.fail(
            self.task["id"], "worker-a", "handler interrupted", retryable=True,
        )
        self.assertEqual(failed["status"], "failed")
        self.assertIsNone(failed["worker_id"])
        self.assertIsNone(failed["lease_expires_at"])
        self.assertIsNone(failed["result"])
        self.assertEqual(
            self.store.events(self.task["id"])[-1]["event"],
            "task_plan_step_worker_finalization_recovery_required",
        )
        self.assertIsNone(self.store.claim_next("ordinary-worker"))

    def test_cooperative_cancellation_cannot_finalize_pending_plan_dispatch(self):
        self.store.cancel(self.task["id"], requested_by="owner")
        finalized = self.store.finish_cancelled(self.task["id"], "worker-a")
        self.assertEqual(finalized["status"], "failed")
        self.assertTrue(finalized["cancel_requested"])
        self.assertEqual(
            self.store.events(self.task["id"])[-1]["event"],
            "task_plan_step_worker_finalization_recovery_required",
        )
        self.assertIsNone(self.store.claim_next("ordinary-worker"))

    def test_cancelled_pending_step_is_reconciled_before_cancellation_finalizes(self):
        self.store.cancel(self.task["id"], requested_by="owner")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        self.assertIsNone(self.store.claim_next("ordinary-worker"))
        quarantined = self.store.get(self.task["id"])
        self.assertEqual(quarantined["status"], "failed")
        self.assertTrue(quarantined["cancel_requested"])

        claimed = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker",
            expected_version=self.pending["version"], step_id="publish", actor_id="operator-lease",
        )
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_not_executed",
            },
        )
        service.resolve(
            self.task["id"], claimed["worker_id"], self.plan, "publish",
            actor_id="operator-cancel", expected_version=self.pending["version"],
            resolution="confirmed_not_executed", resolution_reference="cancelled-run",
        )
        final = self.store.get(self.task["id"])
        self.assertEqual(final["status"], "cancelled")
        self.assertIsNone(final["worker_id"])
        self.assertIsNone(final["lease_expires_at"])
        recovery_event = self.store.events(self.task["id"])[-1]
        self.assertEqual(recovery_event["event"], "task_plan_step_recovery_not_executed")
        self.assertEqual(recovery_event["details"]["next_task_status"], "cancelled")
        self.assertEqual(recovery_event["details"]["actor_id"], "operator-cancel")
        self.assertEqual(recovery_event["details"]["resolution_reference"], "cancelled-run")
        self.assertEqual(
            [event["sequence"] for event in self.store.events(self.task["id"])],
            sorted(event["sequence"] for event in self.store.events(self.task["id"])),
        )

    def test_recovery_worker_lease_loss_preserves_pending_step_for_next_reviewer(self):
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        first = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker-a",
            expected_version=self.pending["version"], step_id="publish", actor_id="operator-lease",
        )
        self.assertEqual(first["attempts"], 1)

        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        self.assertIsNone(self.store.claim_next("ordinary-worker"))
        quarantined = self.store.get(self.task["id"])
        self.assertEqual(quarantined["status"], "failed")
        self.assertEqual(quarantined["attempts"], 1)
        self.assertEqual(
            self.store.events(self.task["id"])[-1]["event"],
            "task_plan_step_worker_lease_expired",
        )

        second = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker-b",
            expected_version=self.pending["version"], step_id="publish", actor_id="operator-lease",
        )
        self.assertEqual(second["status"], "running")
        self.assertTrue(second["worker_id"].startswith("recovery-worker-b:"))
        self.assertEqual(second["attempts"], 1)

    def test_invalid_checkpoint_is_surfaced_as_sanitized_integrity_review(self):
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET digest=? WHERE task_id=?",
                ("0" * 64, self.task["id"]),
            )
        candidates = self.store.list_task_plan_recovery_candidates()
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["integrity_status"], "invalid")
        self.assertIsNone(candidate["pending_step_id"])
        self.assertIsNone(candidate["plan_digest"])
        self.assertNotIn("checkpoint_json", candidate)
        self.assertNotIn("owner_hash", candidate)

    def test_inventory_does_not_materialize_oversized_payload_or_checkpoint(self):
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET payload_json=? WHERE id=?",
                ('"' + ("p" * 1_048_577) + '"', self.task["id"]),
            )
            db.execute(
                "UPDATE agent_task_checkpoints SET checkpoint_json=? WHERE task_id=?",
                ('"' + ("c" * 65_537) + '"', self.task["id"]),
            )

        candidates = self.store.list_task_plan_recovery_candidates()
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["integrity_status"], "invalid")
        self.assertIsNone(candidates[0]["pending_step_id"])
        self.assertIsNone(candidates[0]["plan_digest"])
        self.assertNotIn("payload_json", candidates[0])
        self.assertNotIn("checkpoint_json", candidates[0])

    def test_inventory_quarantines_validly_hashed_checkpoint_with_wrong_plan_identity(self):
        checkpoint = dict(self.pending["checkpoint"])
        checkpoint["working_state"] = dict(checkpoint["working_state"])
        checkpoint["working_state"]["task_plan_digest"] = "0" * 64
        encoded, digest = self.store._validate_checkpoint(checkpoint)
        self.assertEqual(
            hashlib.sha256(encoded.encode("utf-8")).hexdigest(), digest,
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET checkpoint_json=?,digest=? WHERE task_id=?",
                (encoded, digest, self.task["id"]),
            )

        candidates = self.store.list_task_plan_recovery_candidates()
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["integrity_status"], "invalid")
        self.assertIsNone(candidates[0]["pending_step_id"])
        self.assertIsNone(candidates[0]["plan_digest"])
        self.assertNotIn("payload_json", candidates[0])

    def test_recovery_claim_rejects_checkpoint_with_wrong_submitted_plan_identity(self):
        checkpoint = dict(self.pending["checkpoint"])
        checkpoint["working_state"] = dict(checkpoint["working_state"])
        checkpoint["working_state"]["task_plan_digest"] = "0" * 64
        encoded, digest = self.store._validate_checkpoint(checkpoint)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET checkpoint_json=?,digest=? WHERE task_id=?",
                (encoded, digest, self.task["id"]),
            )
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )

        with self.assertRaisesRegex(ValueError, "plan identity"):
            self.store.claim_task_plan_recovery(
                self.task["id"], "recovery-worker",
                expected_version=self.pending["version"], step_id="publish",
                actor_id="operator-identity",
            )
        self.assertEqual(self.store.get(self.task["id"])["worker_id"], "worker-a")

    def test_store_rejects_unenveloped_recovered_step_result(self):
        with self.assertRaisesRegex(ValueError, "result envelope is malformed"):
            self.store.resolve_task_plan_step_recovery(
                self.task["id"], "worker-a", self.plan, "publish",
                expected_version=self.pending["version"],
                resolution="confirmed_completed",
                resolution_reference="incident-direct-call",
                actor_id="operator-direct",
                step_result={"result": {"status": "completed"}},
            )
        current = self.store.get_checkpoint(self.task["id"], "worker-a")
        self.assertEqual(current["checkpoint"]["pending_step_id"], "publish")
        self.assertEqual(current["version"], self.pending["version"])

    def test_recovery_resolution_rejects_plan_not_bound_to_submission(self):
        claimed = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker",
            expected_version=self.pending["version"], step_id="publish",
            actor_id="operator-identity",
        )
        altered_plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Different submitted intent", "depends_on": []}]}
        with self.assertRaisesRegex(ValueError, "submitted task plan"):
            self.store.resolve_task_plan_step_recovery(
                self.task["id"], claimed["worker_id"], altered_plan, "publish",
                expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="plan-binding-review",
                actor_id="operator-identity",
            )
        current = self.store.get_checkpoint(self.task["id"], claimed["worker_id"])
        self.assertEqual(current["checkpoint"]["pending_step_id"], "publish")

    def test_expired_deadline_allows_reconciliation_but_never_requeues_execution(self):
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at=?,lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        claimed = self.store.claim_task_plan_recovery(
            self.task["id"], "recovery-worker",
            expected_version=self.pending["version"], step_id="publish", actor_id="operator-lease",
        )
        self.assertEqual(claimed["status"], "running")
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_not_executed",
            },
        )
        resolved = service.resolve(
            self.task["id"], claimed["worker_id"], self.plan, "publish",
            actor_id="operator-deadline", expected_version=self.pending["version"],
            resolution="confirmed_not_executed", resolution_reference="deadline-review",
        )
        final = self.store.get(self.task["id"])
        self.assertEqual(final["status"], "failed")
        self.assertIsNone(final["worker_id"])
        self.assertIsNone(final["lease_expires_at"])
        self.assertIsNone(resolved["checkpoint"]["pending_step_id"])
        self.assertIsNone(self.store.claim_next("ordinary-worker"))

    def test_replacement_worker_resumes_after_verified_not_executed_recovery(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        plan = {"schema_version": 1, "steps": [
            {"id": "prepare", "title": "Prepare", "depends_on": []},
            {"id": "publish", "title": "Publish", "depends_on": ["prepare"]},
            {"id": "notify", "title": "Notify", "depends_on": ["publish"]},
        ]}
        calls = []
        publish_idempotency_keys = []
        def prepare(**kwargs):
            calls.append("prepare")
            return {"status": "completed", "artifact": "ready"}
        def interrupted_publish(**kwargs):
            calls.append("publish-before-crash")
            publish_idempotency_keys.append(kwargs["idempotency_key"])
            raise RuntimeError("worker process interrupted during dispatch")
        first_runner = TaskOrchestrator(
            task_store=self.store, handlers={"prepare": prepare, "publish": interrupted_publish,
                                               "notify": lambda **_: {"status": "completed"}},
            max_steps_per_run=1,
        )
        first = first_runner.run(task["id"], "worker-a", plan)
        self.assertEqual(first["status"], "yielded")
        self.assertEqual(first["completed_step_ids"], ["prepare"])
        interrupted = first_runner.run(task["id"], "worker-a", plan)
        self.assertEqual(interrupted["status"], "recovery_required")
        self.assertEqual(interrupted["step_id"], "publish")
        checkpoint = self.store.get_checkpoint(task["id"], "worker-a")
        self.assertEqual(checkpoint["checkpoint"]["completed_step_ids"], ["prepare"])

        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )
        claimed = self.store.claim_task_plan_recovery(
            task["id"], "recovery-worker", expected_version=checkpoint["version"],
            step_id="publish", actor_id="operator-resume",
        )
        service = TaskPlanRecoveryService(
            task_store=self.store, authorize=lambda **_: True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_not_executed",
            },
        )
        service.resolve(
            task["id"], claimed["worker_id"], plan, "publish", actor_id="operator-resume",
            expected_version=claimed["version"], resolution="confirmed_not_executed",
            resolution_reference="incident-resume-1",
        )
        replacement_claim = self.store.claim_next("worker-b")
        self.assertEqual(replacement_claim["id"], task["id"])

        def publish(**kwargs):
            calls.append("publish-after-recovery")
            publish_idempotency_keys.append(kwargs["idempotency_key"])
            self.assertEqual(kwargs["prior_results"]["prepare"]["result"]["artifact"], "ready")
            return {"status": "completed", "external_id": "published"}
        def notify(**kwargs):
            calls.append("notify")
            self.assertEqual(kwargs["prior_results"]["publish"]["result"]["external_id"], "published")
            return {"status": "completed", "sent": True}
        replacement_runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"prepare": lambda **_: calls.append("prepare-replayed") or {"status": "completed"},
                      "publish": publish, "notify": notify},
        )
        resumed = replacement_runner.run(task["id"], "worker-b", plan)
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["completed_step_ids"], ["prepare", "publish", "notify"])
        self.assertEqual(resumed["executed_this_run"], 2)
        self.assertEqual(calls, ["prepare", "publish-before-crash",
                                 "publish-after-recovery", "notify"])
        self.assertEqual(publish_idempotency_keys, [
            task["id"] + ":publish", task["id"] + ":publish",
        ])

        terminal_result = {
            "status": "completed",
            "task_plan_completed_step_ids": resumed["completed_step_ids"],
            "task_plan_step_results": resumed["step_result_records"],
            "task_plan_step_result_records_omitted": resumed["step_result_records_omitted"],
        }
        self.store.complete(task["id"], "worker-b", terminal_result)
        durable = self.store.get(task["id"])
        self.assertEqual(durable["status"], "succeeded")
        self.assertEqual(
            durable["result"]["task_plan_step_results"]["publish"]["provenance"]["origin"],
            "handler_execution",
        )
        self.assertEqual(
            durable["result"]["task_plan_step_results"]["notify"]["result"]["sent"],
            True,
        )

    def test_stale_recovery_worker_cannot_resolve_after_same_label_reclaims_lease(self):
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        first = self.store.claim_task_plan_recovery(
            self.task["id"], "shared-reviewer",
            expected_version=self.pending["version"], step_id="publish",
            actor_id="operator-first",
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.task["id"]),
            )
        second = self.store.claim_task_plan_recovery(
            self.task["id"], "shared-reviewer",
            expected_version=self.pending["version"], step_id="publish",
            actor_id="operator-second",
        )
        self.assertNotEqual(first["worker_id"], second["worker_id"])
        calls = []
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: calls.append("authorize") or True,
            verify_outcome=lambda **_: calls.append("verify") or {
                "verified": True, "resolution": "confirmed_not_executed",
            },
        )
        with self.assertRaisesRegex(ValueError, "not owned"):
            service.resolve(
                self.task["id"], first["worker_id"], self.plan, "publish",
                actor_id="operator-first", expected_version=self.pending["version"],
                resolution="confirmed_not_executed", resolution_reference="stale-review",
            )
        self.assertEqual(calls, [])
        resolved = service.resolve(
            self.task["id"], second["worker_id"], self.plan, "publish",
            actor_id="operator-second", expected_version=self.pending["version"],
            resolution="confirmed_not_executed", resolution_reference="current-review",
        )
        self.assertIsNone(resolved["checkpoint"]["pending_step_id"])

    def test_recovery_claim_rejects_active_lease(self):
        with self.assertRaisesRegex(ValueError, "active worker lease"):
            self.store.claim_task_plan_recovery(
                self.task["id"], "recovery-worker",
                expected_version=self.pending["version"],
                step_id="publish", actor_id="operator-lease",
            )

    def test_verified_resolution_commits_through_store(self):
        authorized_actors = []
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **kwargs: authorized_actors.append(kwargs["actor_id"]) or True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_completed",
                "step_result": {"status": "completed", "external_id": "published-1"},
            },
        )
        result = service.resolve(
            self.task["id"], "worker-a", self.plan, "publish",
            actor_id="operator-1",
            expected_version=self.pending["version"],
            resolution="confirmed_completed",
            resolution_reference="incident-3",
        )
        self.assertEqual(authorized_actors, ["operator-1"])
        audit_event = self.store.events(self.task["id"])[-1]
        self.assertEqual(audit_event["event"], "task_plan_step_recovery_completed")
        self.assertEqual(audit_event["details"]["actor_id"], "operator-1")
        self.assertEqual(audit_event["details"]["resolution_reference"], "incident-3")
        self.assertEqual(audit_event["details"]["recovery_resolution"], "confirmed_completed")
        self.assertEqual(audit_event["details"]["previous_version"], self.pending["version"])
        self.assertEqual(audit_event["details"]["version"], self.pending["version"] + 1)
        self.assertEqual(audit_event["details"]["checkpoint_digest"], result["digest"])
        self.assertEqual(
            audit_event["details"]["result_sha256"],
            hashlib.sha256(json.dumps(
                result["checkpoint"]["working_state"]["task_plan_step_results"]["publish"],
                ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")).hexdigest(),
        )
        self.assertIsNone(result["checkpoint"]["pending_step_id"])
        self.assertEqual(
            result["checkpoint"]["working_state"]["task_plan_completed_step_ids"],
            ["publish"],
        )
        stored = result["checkpoint"]["working_state"]["task_plan_step_results"]["publish"]
        self.assertEqual(audit_event["details"]["plan_digest"], stored["plan_digest"])
        self.assertEqual(stored["result"]["external_id"], "published-1")
        self.assertEqual(stored["provenance"]["origin"], "operator_recovery")
        self.assertEqual(stored["provenance"]["trust"], "untrusted_data")
        self.assertEqual(stored["provenance"]["actor_id"], "operator-1")
        self.assertEqual(stored["provenance"]["resolution_reference"], "incident-3")

        dispatches = []
        orchestrator = TaskOrchestrator(
            task_store=self.store,
            handlers={"publish": lambda **kwargs: dispatches.append(kwargs) or {"unexpected": True}},
        )
        resumed = orchestrator.run(self.task["id"], "worker-a", self.plan)
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["executed_this_run"], 0)
        self.assertEqual(dispatches, [])


if __name__ == "__main__":
    unittest.main()
