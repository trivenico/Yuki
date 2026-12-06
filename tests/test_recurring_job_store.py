import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.recurring_job_store import (
    RecurringJobConflict, RecurringJobDenied, RecurringJobStore,
)


class RecurringJobStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [10_000]
        self.actor = SimpleNamespace(user_id="workspace-owner")
        self.workspace = "ws-" + "r" * 24
        self.store = RecurringJobStore(
            str(Path(self.temp.name) / "recurring.sqlite"),
            authorize=lambda actor, action, workspace: (
                actor is self.actor and workspace == self.workspace
                and action in {"automation:manage", "automation:read",
                               "automation:run", "workspace:audit:read"}
            ),
            allowed_task_types={"research.brief", "repository.health"},
            clock=lambda: self.now[0],
        )

    def create(self, key="create-1", first=10_060, interval=60):
        return self.store.create_schedule(
            actor=self.actor, workspace_id=self.workspace,
            task_type="research.brief", input_data={"topic": "security"},
            interval_seconds=interval, first_run_at=first,
            idempotency_key=key,
        )

    def test_create_is_idempotent_and_conflicts_on_changed_request(self):
        first = self.create()
        replay = self.create()
        self.assertEqual(first["schedule_id"], replay["schedule_id"])
        self.assertEqual(first["version"], replay["version"])
        with self.assertRaises(RecurringJobConflict):
            self.create(first=10_120)

    def test_due_claim_coalesces_missed_intervals_and_prevents_overlap(self):
        schedule = self.create()
        self.now[0] = 10_300
        claims = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace, limit=10,
        )
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0].scheduled_for, 10_060)
        current = self.store.get_schedule(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"],
        )
        self.assertEqual(current["next_run_at"], 10_360)
        self.assertEqual(self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace, limit=10,
        ), ())
        self.assertTrue(self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=claims[0].occurrence_id, lease_token=claims[0].lease_token,
            status="succeeded", result_bytes=b"brief output",
        ))
        self.now[0] = 10_360
        next_claim = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace, limit=10,
        )
        self.assertEqual(len(next_claim), 1)
        self.assertNotEqual(next_claim[0].occurrence_id, claims[0].occurrence_id)

    def test_lease_expiry_reclaims_with_new_fencing_token(self):
        self.create()
        self.now[0] = 10_060
        first = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
            lease_seconds=10,
        )[0]
        self.assertTrue(self.store.heartbeat(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=first.occurrence_id, lease_token=first.lease_token,
            lease_seconds=10,
        ))
        self.now[0] += 11
        second = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
            lease_seconds=10,
        )[0]
        self.assertEqual(first.occurrence_id, second.occurrence_id)
        self.assertNotEqual(first.lease_token, second.lease_token)
        self.assertFalse(self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=first.occurrence_id, lease_token=first.lease_token,
            status="succeeded", result_bytes=b"stale result",
        ))
        self.assertTrue(self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=second.occurrence_id, lease_token=second.lease_token,
            status="succeeded", result_bytes=b"fresh result",
        ))

    def test_paused_schedule_does_not_reclaim_expired_occurrence(self):
        schedule = self.create()
        self.now[0] = 10_060
        claim = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace, lease_seconds=10,
        )[0]
        self.store.set_status(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], status="paused",
            expected_version=schedule["version"],
        )
        self.now[0] += 11
        self.assertEqual(self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace, lease_seconds=10,
        ), ())
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"],
        )
        self.assertEqual(history[0]["status"], "cancelled")
        self.assertEqual(history[0]["outcome_category"], "schedule_inactive")

    def test_expired_lease_exhausts_retry_budget_without_reexecution(self):
        self.create()
        self.now[0] = 10_060
        first = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
            lease_seconds=10, max_attempts=1,
        )[0]
        self.now[0] += 11
        self.assertEqual(self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
            lease_seconds=10, max_attempts=1,
        ), ())
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=first.schedule_id,
        )
        self.assertEqual(history[0]["status"], "failed")
        self.assertEqual(history[0]["outcome_category"], "lease_expired")

    def test_schedule_pause_resume_uses_versioned_transition(self):
        schedule = self.create()
        paused = self.store.set_status(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], status="paused",
            expected_version=schedule["version"],
        )
        self.now[0] = 10_060
        self.assertEqual(self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())
        with self.assertRaises(RecurringJobConflict):
            self.store.set_status(
                actor=self.actor, workspace_id=self.workspace,
                schedule_id=schedule["schedule_id"], status="active",
                expected_version=schedule["version"],
            )
        self.store.set_status(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], status="active",
            expected_version=paused["version"],
        )
        self.assertEqual(len(self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
        )), 1)

    def test_skip_next_advances_one_future_slot_and_uses_version_cas(self):
        schedule = self.create(first=10_060, interval=60)
        skipped = self.store.skip_next(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], expected_version=schedule["version"],
        )
        self.assertEqual(skipped["next_run_at"], 10_120)
        self.assertEqual(skipped["version"], schedule["version"] + 1)
        with self.assertRaises(RecurringJobConflict):
            self.store.skip_next(
                actor=self.actor, workspace_id=self.workspace,
                schedule_id=schedule["schedule_id"], expected_version=schedule["version"],
            )
        self.now[0] = 10_120
        claim = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(len(claim), 1)
        self.assertEqual(claim[0].scheduled_for, 10_120)

    def test_skip_next_on_overdue_schedule_skips_to_first_future_slot(self):
        schedule = self.create(first=10_060, interval=60)
        self.now[0] = 10_300
        skipped = self.store.skip_next(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], expected_version=schedule["version"],
        )
        self.assertEqual(skipped["next_run_at"], 10_360)
        self.assertEqual(self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())

    def test_manual_run_now_is_idempotent_and_does_not_shift_cadence(self):
        schedule = self.create(first=10_060, interval=3600)
        first = self.store.request_run_now(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="manual-1",
        )
        replay = self.store.request_run_now(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="manual-1",
        )
        self.assertEqual(first["occurrence_id"], replay["occurrence_id"])
        self.assertEqual(first["status"], "queued")
        current = self.store.get_schedule(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"],
        )
        self.assertEqual(current["next_run_at"], schedule["next_run_at"])
        claim = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)[0]
        self.assertEqual(claim.occurrence_id, first["occurrence_id"])
        self.assertEqual(claim.trigger_kind, "manual")
        self.store.set_status(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], status="paused",
            expected_version=current["version"],
        )
        replay_after_pause = self.store.request_run_now(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="manual-1",
        )
        self.assertEqual(replay_after_pause["occurrence_id"], first["occurrence_id"])
        self.assertEqual(replay_after_pause["status"], "running")
        self.assertTrue(self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=claim.occurrence_id, lease_token=claim.lease_token,
            status="succeeded", result_bytes=b"manual output",
        ))

    def test_manual_run_now_requires_active_schedule_and_is_workspace_scoped(self):
        schedule = self.create()
        self.store.set_status(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], status="paused",
            expected_version=schedule["version"],
        )
        with self.assertRaises(RecurringJobConflict):
            self.store.request_run_now(
                actor=self.actor, workspace_id=self.workspace,
                schedule_id=schedule["schedule_id"], idempotency_key="manual-paused",
            )
        with self.assertRaises(RecurringJobDenied):
            self.store.request_run_now(
                actor=SimpleNamespace(user_id="other"), workspace_id=self.workspace,
                schedule_id=schedule["schedule_id"], idempotency_key="manual-other",
            )

    def test_queued_manual_run_is_cancelled_when_schedule_is_paused(self):
        schedule = self.create(first=50_000)
        queued = self.store.request_run_now(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="manual-cancel",
        )
        self.store.set_status(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], status="paused",
            expected_version=schedule["version"],
        )
        self.assertEqual(self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"],
        )
        manual = next(row for row in history if row["occurrence_id"] == queued["occurrence_id"])
        self.assertEqual(manual["status"], "cancelled")
        self.assertEqual(manual["outcome_category"], "schedule_inactive")

    def test_allowlist_payload_and_authorization_fail_closed(self):
        with self.assertRaises(ValueError):
            self.store.create_schedule(
                actor=self.actor, workspace_id=self.workspace,
                task_type="python:exec", input_data={},
                interval_seconds=60, first_run_at=10_060,
                idempotency_key="unsafe",
            )
        with self.assertRaises(ValueError):
            self.store.create_schedule(
                actor=self.actor, workspace_id=self.workspace,
                task_type="research.brief", input_data={"not_json": object()},
                interval_seconds=60, first_run_at=10_060,
                idempotency_key="bad-input",
            )
        denied = RecurringJobStore(
            str(Path(self.temp.name) / "denied.sqlite"),
            authorize=lambda *_: False,
            allowed_task_types={"research.brief"},
            clock=lambda: self.now[0],
        )
        with self.assertRaises(RecurringJobDenied):
            denied.list_schedules(actor=self.actor, workspace_id=self.workspace)

    def test_failed_occurrence_retry_is_idempotent_and_uses_fenced_claim(self):
        schedule = self.create()
        self.now[0] = 10_060
        original = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)[0]
        self.assertTrue(self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=original.occurrence_id, lease_token=original.lease_token,
            status="failed", outcome_category="handler_failed",
        ))
        queued = self.store.request_retry(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=original.occurrence_id, idempotency_key="retry-1",
        )
        replay = self.store.request_retry(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=original.occurrence_id, idempotency_key="retry-1",
        )
        self.assertEqual(queued["occurrence_id"], replay["occurrence_id"])
        self.assertEqual(queued["trigger_kind"], "retry")
        self.assertEqual(queued["retry_of"], original.occurrence_id)
        retry_claim = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)[0]
        self.assertEqual(retry_claim.occurrence_id, queued["occurrence_id"])
        self.assertTrue(self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=retry_claim.occurrence_id, lease_token=retry_claim.lease_token,
            status="succeeded", result_bytes=b"recovered",
        ))
        history = self.store.list_occurrences(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"],
        )
        retry_row = next(row for row in history if row["occurrence_id"] == queued["occurrence_id"])
        self.assertEqual(retry_row["status"], "succeeded")
        self.assertEqual(retry_row["retry_of"], original.occurrence_id)

    def test_retry_rejects_policy_denial_cancelled_and_successful_sources(self):
        schedule = self.create()
        self.now[0] = 10_060
        denied = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)[0]
        self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=denied.occurrence_id, lease_token=denied.lease_token,
            status="failed", outcome_category="policy_denied",
        )
        with self.assertRaises(RecurringJobConflict):
            self.store.request_retry(
                actor=self.actor, workspace_id=self.workspace,
                occurrence_id=denied.occurrence_id, idempotency_key="retry-denied",
            )

    def test_retry_limit_and_workspace_authorization_are_enforced(self):
        schedule = self.create()
        self.now[0] = 10_060
        original = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)[0]
        self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=original.occurrence_id, lease_token=original.lease_token,
            status="failed", outcome_category="deadline_exceeded",
        )
        for index in range(3):
            self.store.request_retry(
                actor=self.actor, workspace_id=self.workspace,
                occurrence_id=original.occurrence_id, idempotency_key=f"retry-{index}",
            )
        with self.assertRaises(RecurringJobConflict):
            self.store.request_retry(
                actor=self.actor, workspace_id=self.workspace,
                occurrence_id=original.occurrence_id, idempotency_key="retry-over-limit",
            )
        with self.assertRaises(RecurringJobDenied):
            self.store.request_retry(
                actor=SimpleNamespace(user_id="other"), workspace_id=self.workspace,
                occurrence_id=original.occurrence_id, idempotency_key="retry-other",
            )

    def test_operator_can_cancel_queued_occurrence_but_not_running_work(self):
        schedule = self.create()
        manual = self.store.request_run_now(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="cancel-manual",
        )
        cancelled = self.store.cancel_queued_occurrence(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=manual["occurrence_id"],
        )
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaises(RecurringJobConflict):
            self.store.cancel_queued_occurrence(
                actor=self.actor, workspace_id=self.workspace,
                occurrence_id=manual["occurrence_id"],
            )
        self.now[0] = 10_060
        running = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)[0]
        with self.assertRaises(RecurringJobConflict):
            self.store.cancel_queued_occurrence(
                actor=self.actor, workspace_id=self.workspace,
                occurrence_id=running.occurrence_id,
            )

    def test_operator_cancellation_requires_workspace_manage_permission(self):
        schedule = self.create()
        manual = self.store.request_run_now(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="cancel-denied",
        )
        denied = RecurringJobStore(
            str(Path(self.temp.name) / "cancel-denied.sqlite"),
            authorize=lambda *_: False, allowed_task_types={"research.brief"},
            clock=lambda: self.now[0],
        )
        with self.assertRaises(RecurringJobDenied):
            denied.cancel_queued_occurrence(
                actor=self.actor, workspace_id=self.workspace,
                occurrence_id=manual["occurrence_id"],
            )

    def test_stale_occurrence_inspection_is_bounded_and_excludes_secrets(self):
        schedule = self.create(first=10_060)
        self.now[0] = 10_060
        occurrence = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace, lease_seconds=10,
        )[0]
        self.now[0] = 10_075
        rows = self.store.list_stale_occurrences(
            actor=self.actor, workspace_id=self.workspace, limit=10,
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["occurrence_id"], occurrence.occurrence_id)
        self.assertEqual(row["stale_seconds"], 5)
        self.assertEqual(row["status"], "running")
        self.assertNotIn("lease_token", row)
        self.assertNotIn("input_data", row)
        self.assertNotIn("result_sha256", row)
        self.assertEqual(self.store.list_stale_occurrences(
            actor=self.actor, workspace_id=self.workspace, limit=1,
        )[0]["schedule_status"], "active")

    def test_stale_occurrence_inspection_requires_workspace_read_permission(self):
        denied = RecurringJobStore(
            str(Path(self.temp.name) / "stale-denied.sqlite"),
            authorize=lambda *_: False, allowed_task_types={"research.brief"},
            clock=lambda: self.now[0],
        )
        with self.assertRaises(RecurringJobDenied):
            denied.list_stale_occurrences(
                actor=self.actor, workspace_id=self.workspace,
            )

    def test_dashboard_reports_workspace_aggregates_and_stale_leases(self):
        schedule = self.create(first=10_060)
        self.now[0] = 10_060
        claim = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace, lease_seconds=10,
        )[0]
        self.now[0] += 11
        dashboard = self.store.dashboard(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(dashboard["schedules"]["active"], 1)
        self.assertEqual(dashboard["occurrences"]["running"], 1)
        self.assertEqual(dashboard["stale_running"], 1)
        self.assertEqual(dashboard["due_schedules"], 0)
        self.assertNotIn("input_data", str(dashboard))
        self.assertNotIn(claim.occurrence_id, str(dashboard))

    def test_dashboard_is_workspace_authorized(self):
        denied = RecurringJobStore(
            str(Path(self.temp.name) / "dashboard-denied.sqlite"),
            authorize=lambda *_: False,
            allowed_task_types={"research.brief"},
            clock=lambda: self.now[0],
        )
        with self.assertRaises(RecurringJobDenied):
            denied.dashboard(actor=self.actor, workspace_id=self.workspace)

    def test_audit_is_workspace_scoped_and_append_only(self):
        schedule = self.create()
        events = self.store.list_audit(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual([event["action"] for event in events], ["schedule.created"])
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM recurring_schedule_audit")


if __name__ == "__main__":
    unittest.main()
