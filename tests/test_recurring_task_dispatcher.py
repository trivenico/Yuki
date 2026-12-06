import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.recurring_job_store import RecurringJobStore
from automation.recurring_task_dispatcher import RecurringTaskDispatcher
from automation.recurring_execution_policy import RecurringExecutionDecision


class RecurringTaskDispatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [20_000]
        self.actor = SimpleNamespace(user_id="scheduler-principal")
        self.workspace = "ws-" + "d" * 24
        self.store = RecurringJobStore(
            str(Path(self.temp.name) / "dispatcher.sqlite"),
            authorize=lambda actor, action, workspace: (
                actor is self.actor and workspace == self.workspace
                and action in {"automation:manage", "automation:read", "automation:run"}
            ),
            allowed_task_types={"research.brief", "project.health"},
            clock=lambda: self.now[0],
        )
        self.store.create_schedule(
            actor=self.actor, workspace_id=self.workspace,
            task_type="research.brief", input_data={"query": "Yuki"},
            interval_seconds=60, first_run_at=20_000,
            idempotency_key="dispatch-1",
        )

    def dispatcher(self, handler, execute=None, authorize=None):
        def bounded(handler_fn, payload, occurrence_id, timeout):
            if execute is not None:
                return execute(handler_fn, payload, occurrence_id, timeout)
            return handler_fn(payload, occurrence_id)
        return RecurringTaskDispatcher(
            store=self.store,
            handlers={"research.brief": handler},
            authorize=authorize or (lambda actor, action, workspace: (
                actor is self.actor and workspace == self.workspace and action == "automation:run"
            )),
            execute=bounded,
            policy_check=lambda actor, workspace, occurrence: RecurringExecutionDecision(
                True, "allowed", "read_only", "test-v1",
            ),
            max_handler_seconds=30,
            max_batch=10,
        )

    def test_runs_only_registered_handler_and_persists_digest(self):
        seen = []
        dispatcher = self.dispatcher(
            lambda payload, occurrence_id: (
                seen.append((payload, occurrence_id)) or b"daily brief"
            )
        )
        report = dispatcher.run_cycle(
            actor=self.actor, workspace_id=self.workspace, limit=2,
        )
        self.assertEqual((report.claimed, report.succeeded, report.failed), (1, 1, 0))
        self.assertEqual(seen[0][0], {"query": "Yuki"})
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.store.list_schedules(
                actor=self.actor, workspace_id=self.workspace,
            )[0]["schedule_id"],
        )
        self.assertEqual(history[0]["status"], "succeeded")
        self.assertEqual(len(history[0]["result_sha256"]), 64)

    def test_handler_failure_is_sanitized_and_recorded(self):
        def fail(payload, occurrence_id):
            raise RuntimeError("provider secret must not be persisted")
        report = self.dispatcher(fail).run_cycle(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual(report.failed, 1)
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.store.list_schedules(
                actor=self.actor, workspace_id=self.workspace,
            )[0]["schedule_id"],
        )
        self.assertEqual(history[0]["outcome_category"], "handler_failed")
        self.assertNotIn("provider secret", str(history))

    def test_timeout_is_recorded_without_exposing_exception(self):
        def timeout(handler, payload, occurrence_id, limit):
            raise TimeoutError("internal runner detail")
        report = self.dispatcher(
            lambda *_: b"never used", execute=timeout,
        ).run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(report.failed, 1)
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.store.list_schedules(
                actor=self.actor, workspace_id=self.workspace,
            )[0]["schedule_id"],
        )
        self.assertEqual(history[0]["outcome_category"], "deadline_exceeded")
        self.assertNotIn("internal runner detail", str(history))

    def test_unauthorized_dispatch_fails_before_claiming(self):
        dispatcher = self.dispatcher(
            lambda *_: b"brief",
            authorize=lambda *_: False,
        )
        with self.assertRaises(PermissionError):
            dispatcher.run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
        )[0].attempt, 1)

    def test_dispatcher_executes_manual_trigger_through_same_fenced_path(self):
        schedule = self.store.list_schedules(
            actor=self.actor, workspace_id=self.workspace,
        )[0]
        queued = self.store.request_run_now(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="manual-dispatch",
        )
        seen = []
        dispatcher = self.dispatcher(
            lambda payload, occurrence_id: (
                seen.append((payload, occurrence_id)) or b"manual brief"
            ),
        )
        report = dispatcher.run_cycle(
            actor=self.actor, workspace_id=self.workspace, limit=1,
        )
        self.assertEqual((report.claimed, report.succeeded, report.failed), (1, 1, 0))
        self.assertEqual(seen[0][1], queued["occurrence_id"])
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"],
        )
        self.assertEqual(history[0]["trigger_kind"], "manual")
        self.assertEqual(history[0]["status"], "succeeded")

    def test_retry_occurrence_rechecks_policy_before_handler(self):
        self.now[0] = 20_000
        original = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
        )[0]
        self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=original.occurrence_id, lease_token=original.lease_token,
            status="failed", outcome_category="handler_failed",
        )
        retry = self.store.request_retry(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=original.occurrence_id, idempotency_key="dispatcher-retry",
        )
        policy_calls = []
        handler_calls = []
        dispatcher = RecurringTaskDispatcher(
            store=self.store,
            handlers={"research.brief": lambda payload, occurrence_id:
                      handler_calls.append(occurrence_id) or b"retried"},
            authorize=lambda actor, action, workspace: True,
            execute=lambda handler, payload, occurrence_id, timeout: handler(payload, occurrence_id),
            policy_check=lambda actor, workspace, occurrence: (
                policy_calls.append(occurrence) or RecurringExecutionDecision(
                    True, "freshly_allowed", "read_only", "policy-v2",
                )
            ),
        )
        report = dispatcher.run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual((report.claimed, report.succeeded, report.failed), (1, 1, 0))
        self.assertEqual(handler_calls, [retry["occurrence_id"]])
        self.assertEqual([item.occurrence_id for item in policy_calls], [retry["occurrence_id"]])

    def test_policy_denial_prevents_handler_execution(self):
        called = []
        dispatcher = RecurringTaskDispatcher(
            store=self.store,
            handlers={"research.brief": lambda *_: called.append(True) or b"brief"},
            authorize=lambda *_: True,
            execute=lambda handler, payload, occurrence_id, timeout: handler(payload, occurrence_id),
            policy_check=lambda *_: RecurringExecutionDecision(
                False, "consent_missing_or_revoked", "external_write", "v1",
            ),
        )
        report = dispatcher.run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(report.failed, 1)
        self.assertEqual(called, [])
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.store.list_schedules(
                actor=self.actor, workspace_id=self.workspace,
            )[0]["schedule_id"],
        )
        self.assertEqual(history[0]["outcome_category"], "policy_denied")

    def test_policy_callback_exception_fails_closed(self):
        dispatcher = RecurringTaskDispatcher(
            store=self.store,
            handlers={"research.brief": lambda *_: b"must not run"},
            authorize=lambda *_: True,
            execute=lambda handler, payload, occurrence_id, timeout: handler(payload, occurrence_id),
            policy_check=lambda *_: (_ for _ in ()).throw(RuntimeError("private detail")),
        )
        report = dispatcher.run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(report.failed, 1)

    def test_cooperative_stop_does_not_claim_unprocessed_occurrences(self):
        self.store.create_schedule(
            actor=self.actor, workspace_id=self.workspace,
            task_type="research.brief", input_data={"query": "second"},
            interval_seconds=60, first_run_at=20_000,
            idempotency_key="dispatch-2",
        )
        calls = []
        dispatcher = self.dispatcher(
            lambda payload, occurrence_id: calls.append(occurrence_id) or b"brief",
        )
        report = dispatcher.run_cycle(
            actor=self.actor, workspace_id=self.workspace, limit=2,
            should_stop=lambda: bool(calls),
        )
        self.assertTrue(report.interrupted)
        self.assertEqual(report.succeeded, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(report.claimed, 1)

    def test_long_first_handler_does_not_age_second_claim(self):
        self.store.create_schedule(
            actor=self.actor, workspace_id=self.workspace,
            task_type="research.brief", input_data={"query": "second"},
            interval_seconds=60, first_run_at=20_000,
            idempotency_key="dispatch-2",
        )
        seen = []
        def execute(handler, payload, occurrence_id, timeout):
            seen.append(payload["query"])
            self.now[0] += 20
            return handler(payload, occurrence_id)
        dispatcher = self.dispatcher(
            lambda payload, occurrence_id: b"brief", execute=execute,
        )
        report = dispatcher.run_cycle(
            actor=self.actor, workspace_id=self.workspace, limit=2,
        )
        self.assertEqual(set(seen), {"Yuki", "second"})
        self.assertEqual((report.claimed, report.succeeded, report.lease_lost), (2, 2, 0))


if __name__ == "__main__":
    unittest.main()
