import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.recurring_automation import AuthenticatedRecurringAutomationAPI
from automation.recurring_job_store import RecurringJobStore
from automation.recurring_alerts import RecurringAlertService, RecurringAlertThresholds
from core.auth import BuiltInAuthService


class Downstream:
    async def __call__(self, scope, receive, send):
        await AuthenticatedRecurringAutomationAPI._respond(send, 404, {"error": "not_found"})


class AuthenticatedRecurringAutomationAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.db"), password_iterations=100_000)
        self.admin = self.auth.bootstrap_admin("automation-admin", "a secure admin password")
        self.session = self.auth.authenticate("automation-admin", "a secure admin password")
        self.member = self.auth.create_account("automation-member", "a secure member password")
        self.member_session = self.auth.authenticate("automation-member", "a secure member password")
        self.workspace = "ws-" + "e" * 24
        self.now = [10_000]
        self.allowed = True
        self.authorize = lambda actor, action, workspace: (
            self.allowed and actor.user_id == self.admin.user_id
            and workspace == self.workspace
            and action in {"automation:read", "automation:manage", "automation:run", "workspace:audit:read"}
        )
        self.store = RecurringJobStore(
            str(root / "recurring.db"), authorize=self.authorize,
            allowed_task_types={"research.brief"}, clock=lambda: self.now[0],
        )
        self.alerts = RecurringAlertService(
            store=self.store, database_path=str(root / "recurring.db"),
            authorize=self.authorize,
            thresholds=RecurringAlertThresholds(stale_running=1, failed_24h=1, due_schedules=10),
            clock=lambda: self.now[0],
        )
        self.api = AuthenticatedRecurringAutomationAPI(
            Downstream(), self.auth, self.store, alert_service=self.alerts,
        )

    def request(self, method, path, token=None, payload=None, headers=(), query=b""):
        async def run():
            sent = []
            body = json.dumps(payload).encode() if payload is not None else b""
            received = False
            async def receive():
                nonlocal received
                if received:
                    return {"type": "http.disconnect"}
                received = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            request_headers = list(headers)
            if token:
                request_headers.append((b"authorization", f"Bearer {token}".encode()))
            await self.api(
                {"type": "http", "method": method, "path": path,
                 "headers": request_headers, "query_string": query},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def create(self, key="create-1"):
        return self.request(
            "POST", f"/v1/workspaces/{self.workspace}/automation/recurring",
            self.session.token,
            {"task_type": "research.brief", "input_data": {"topic": "Yuki"},
             "interval_seconds": 3600, "first_run_at": self.now[0] + 60},
            headers=[(b"idempotency-key", key.encode())],
        )

    def test_reliability_report_endpoint_returns_conservative_empty_sample(self):
        status, response = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring-reliability",
            self.session.token,
        )
        self.assertEqual(status, 200)
        report = response["reliability"]
        self.assertEqual(report["window_days"], 7)
        self.assertEqual(report["overall"]["attempted"], 0)
        self.assertEqual(report["overall"]["confidence"], "insufficient_data")
        self.assertIsNone(report["overall"]["reliability_score"])

    def test_reliability_report_endpoint_is_workspace_authorized_and_bounded(self):
        path = f"/v1/workspaces/{self.workspace}/automation/recurring-reliability"
        self.allowed = False
        status, response = self.request("GET", path, self.session.token)
        self.assertEqual(status, 403)
        self.allowed = True
        status, response = self.request("GET", path, self.session.token, query=b"window_days=31")
        self.assertEqual(status, 400)

    def test_verified_remediation_api_requires_host_verifier_and_is_authenticated(self):
        _, created = self.create()
        schedule_id = created["schedule"]["schedule_id"]
        for index in (1, 2):
            with self.store._connect() as db:
                db.execute("""INSERT INTO recurring_occurrences
                    (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                     started_at,heartbeat_at,finished_at,outcome_category)
                    VALUES(?,?,?,?, 'failed',1,?,?,?,'handler_failed')""",
                    (f"{index + 200:032x}", schedule_id, self.workspace, index,
                     self.now[0] - 5, self.now[0] - 5, self.now[0]))
        self.store._verify_remediation = lambda *args: True
        path = f"/v1/workspaces/{self.workspace}/automation/recurring-remediation-effectiveness"
        payload = {
            "schedule_id": schedule_id, "outcome_category": "handler_failed",
            "evidence_reference": "change-12345678",
        }
        status, result = self.request(
            "POST", path, self.session.token, payload,
            headers=[(b"idempotency-key", b"remediation-api-0001")],
        )
        self.assertEqual(status, 201)
        status, replay = self.request(
            "POST", path, self.session.token, payload,
            headers=[(b"idempotency-key", b"remediation-api-0001")],
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay["remediation"]["event_id"], result["remediation"]["event_id"])
        status, report = self.request("GET", path, self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(report["effectiveness"]["interpretation"],
                         "observational_before_after_not_causal")
        status, _ = self.request("POST", path, payload=payload,
                                 headers=[(b"idempotency-key", b"remediation-api-0002")])
        self.assertEqual(status, 401)

    def test_recommendation_lifecycle_endpoint_is_authenticated_and_workspace_scoped(self):
        _, created = self.create()
        schedule_id = created["schedule"]["schedule_id"]
        for index in (1, 2):
            with self.store._connect() as db:
                db.execute("""INSERT INTO recurring_occurrences
                    (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                     started_at,heartbeat_at,finished_at,outcome_category)
                    VALUES(?,?,?,?, 'failed',1,?,?,?,'handler_failed')""",
                    (f"{index + 300:032x}", schedule_id, self.workspace, index,
                     self.now[0] - 5, self.now[0] - 5, self.now[0]))
        path = f"/v1/workspaces/{self.workspace}/automation/recurring-recommendation-lifecycle"
        status, report = self.request("GET", path, self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(report["lifecycle"]["patterns"][0]["lifecycle_stage"],
                         "awaiting_operator_feedback")
        status, _ = self.request("GET", path)
        self.assertEqual(status, 401)

    def test_recommendation_feedback_endpoints_require_auth_and_idempotency(self):
        _, created = self.create()
        schedule_id = created["schedule"]["schedule_id"]
        for index in (1, 2):
            with self.store._connect() as db:
                db.execute("""INSERT INTO recurring_occurrences
                    (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                     started_at,heartbeat_at,finished_at,outcome_category)
                    VALUES(?,?,?,?, 'failed',1,?,?,?,'handler_failed')""",
                    (f"{index + 100:032x}", schedule_id, self.workspace, index,
                     self.now[0] - 5, self.now[0] - 5, self.now[0]))
        path = f"/v1/workspaces/{self.workspace}/automation/recurring-recommendation-feedback"
        payload = {
            "schedule_id": schedule_id, "outcome_category": "handler_failed",
            "outcome": "accepted",
        }
        status, response = self.request(
            "POST", path, self.session.token, payload,
            headers=[(b"idempotency-key", b"recommendation-feedback-01")],
        )
        self.assertEqual(status, 201)
        event_id = response["feedback"]["event_id"]
        status, replay = self.request(
            "POST", path, self.session.token, payload,
            headers=[(b"idempotency-key", b"recommendation-feedback-01")],
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay["feedback"]["event_id"], event_id)
        status, report = self.request("GET", path, self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(report["recommendation_feedback"]["totals"], {"accepted": 1})
        status, _ = self.request("POST", path, self.session.token, payload)
        self.assertEqual(status, 400)
        self.allowed = False
        status, _ = self.request("POST", path, self.session.token, payload,
                                 headers=[(b"idempotency-key", b"recommendation-feedback-02")])
        self.assertEqual(status, 403)

    def test_failure_pattern_endpoint_is_authenticated_bounded_and_safe(self):
        _, created = self.create()
        schedule_id = created["schedule"]["schedule_id"]
        for index in range(2):
            self.now[0] += 1
            occurrence_id = f"{index + 1:032x}"
            with self.store._connect() as db:
                db.execute("""INSERT INTO recurring_occurrences
                    (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                     started_at,heartbeat_at,finished_at,outcome_category)
                    VALUES(?,?,?,?, 'failed',1,?,?,?,'handler_failed')""",
                    (occurrence_id, schedule_id, self.workspace, index,
                     self.now[0] - 5, self.now[0] - 5, self.now[0]))
        path = f"/v1/workspaces/{self.workspace}/automation/recurring-failure-patterns"
        status, response = self.request("GET", path, self.session.token)
        self.assertEqual(status, 200)
        patterns = response["failure_patterns"]["repeated_patterns"]
        self.assertEqual(len(patterns), 1)
        self.assertEqual(patterns[0]["occurrences"], 2)
        self.assertNotIn("input_data", str(response))
        self.assertNotIn("result_sha256", str(response))
        status, response = self.request("GET", path, query=b"min_occurrences=1")
        self.assertEqual(status, 401)
        status, response = self.request(
            "GET", path, self.session.token, query=b"min_occurrences=1",
        )
        self.assertEqual(status, 400)
        self.allowed = False
        status, response = self.request("GET", path, self.session.token)
        self.assertEqual(status, 403)

    def test_alert_evaluation_and_history_endpoints(self):
        status, evaluated = self.request(
            "POST", f"/v1/workspaces/{self.workspace}/automation/recurring-alerts/evaluate",
            self.session.token, {},
        )
        self.assertEqual(status, 200)
        self.assertEqual(evaluated["evaluation"]["opened"], 0)
        status, active = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring-alerts/alerts",
            self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(active["alerts"], [])
        status, events = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring-alerts/events",
            self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(events["events"], [])

    def test_alert_endpoints_require_workspace_authorization(self):
        self.allowed = False
        status, response = self.request(
            "POST", f"/v1/workspaces/{self.workspace}/automation/recurring-alerts/evaluate",
            self.session.token, {},
        )
        self.assertEqual(status, 403)
        status, response = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring-alerts/alerts",
            self.session.token,
        )
        self.assertEqual(status, 403)

    def test_create_idempotently_list_and_get_schedule(self):
        status, body = self.create()
        self.assertEqual(status, 201)
        schedule = body["schedule"]
        self.assertNotIn("created_by", schedule)
        self.assertNotIn("workspace_id", schedule)
        status, retry = self.create()
        self.assertEqual(status, 201)
        self.assertEqual(retry["schedule"]["schedule_id"], schedule["schedule_id"])
        status, listing = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring",
            self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["schedules"]), 1)
        status, fetched = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring/{schedule['schedule_id']}",
            self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(fetched["schedule"]["schedule_id"], schedule["schedule_id"])

    def test_pause_resume_and_delete_use_version_cas(self):
        _, body = self.create()
        schedule = body["schedule"]
        path = f"/v1/workspaces/{self.workspace}/automation/recurring/{schedule['schedule_id']}"
        status, paused = self.request("POST", path + "/pause", self.session.token,
                                      {"expected_version": schedule["version"]})
        self.assertEqual(status, 200)
        self.assertEqual(paused["schedule"]["status"], "paused")
        status, stale = self.request("POST", path + "/resume", self.session.token,
                                     {"expected_version": schedule["version"]})
        self.assertEqual(status, 409)
        status, resumed = self.request("POST", path + "/resume", self.session.token,
                                       {"expected_version": paused["schedule"]["version"]})
        self.assertEqual(status, 200)
        status, deleted = self.request("DELETE", path, self.session.token,
                                       {"expected_version": resumed["schedule"]["version"]})
        self.assertEqual(status, 200)
        self.assertEqual(deleted["schedule"]["status"], "deleted")

    def test_skip_next_requires_version_and_updates_schedule(self):
        _, body = self.create()
        schedule = body["schedule"]
        path = (f"/v1/workspaces/{self.workspace}/automation/recurring/"
                f"{schedule['schedule_id']}/skip-next")
        status, skipped = self.request(
            "POST", path, self.session.token,
            {"expected_version": schedule["version"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(skipped["schedule"]["next_run_at"], schedule["next_run_at"] + 3600)
        status, stale = self.request(
            "POST", path, self.session.token,
            {"expected_version": schedule["version"]},
        )
        self.assertEqual(status, 409)

    def test_run_now_returns_durable_manual_occurrence_and_replays_idempotently(self):
        _, body = self.create()
        schedule = body["schedule"]
        path = (f"/v1/workspaces/{self.workspace}/automation/recurring/"
                f"{schedule['schedule_id']}/run-now")
        headers = [(b"idempotency-key", b"manual-api-1")]
        status, queued = self.request("POST", path, self.session.token, {}, headers=headers)
        self.assertEqual(status, 202)
        self.assertEqual(queued["occurrence"]["status"], "queued")
        self.assertEqual(queued["occurrence"]["trigger_kind"], "manual")
        status, replay = self.request("POST", path, self.session.token, {}, headers=headers)
        self.assertEqual(status, 202)
        self.assertEqual(replay["occurrence"]["occurrence_id"],
                         queued["occurrence"]["occurrence_id"])
        current = self.store.get_schedule(
            actor=self.admin, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"],
        )
        self.assertEqual(current["next_run_at"], schedule["next_run_at"])

    def test_run_now_requires_idempotency_key_and_empty_body(self):
        _, body = self.create()
        path = (f"/v1/workspaces/{self.workspace}/automation/recurring/"
                f"{body['schedule']['schedule_id']}/run-now")
        status, response = self.request("POST", path, self.session.token, {})
        self.assertEqual(status, 400)
        self.assertEqual(response["error"], "idempotency_key_required")
        status, response = self.request(
            "POST", path, self.session.token, {"schedule_id": "forged"},
            headers=[(b"idempotency-key", b"manual-api-2")],
        )
        self.assertEqual(status, 400)

    def test_rejects_untrusted_task_type_fields_and_missing_idempotency(self):
        payload = {"task_type": "shell.exec", "input_data": {}, "interval_seconds": 60,
                   "first_run_at": self.now[0] + 60}
        status, _ = self.request(
            "POST", f"/v1/workspaces/{self.workspace}/automation/recurring",
            self.session.token, payload, headers=[(b"idempotency-key", b"bad-task")],
        )
        self.assertEqual(status, 400)
        status, body = self.request(
            "POST", f"/v1/workspaces/{self.workspace}/automation/recurring",
            self.session.token, {**payload, "task_type": "research.brief", "owner_id": "forged"},
            headers=[(b"idempotency-key", b"extra-field")],
        )
        self.assertEqual(status, 400)
        status, body = self.request(
            "POST", f"/v1/workspaces/{self.workspace}/automation/recurring",
            self.session.token, {**payload, "task_type": "research.brief"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "idempotency_key_required")

    def test_non_authorized_member_and_policy_denial_fail_closed(self):
        status, body = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring",
            self.member_session.token,
        )
        self.assertEqual(status, 403)
        self.allowed = False
        status, body = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring",
            self.session.token,
        )
        self.assertEqual(status, 403)

    def test_occurrence_history_and_audit_are_safe_and_scoped(self):
        _, body = self.create()
        schedule = body["schedule"]
        self.now[0] = schedule["next_run_at"]
        occurrence = self.store.claim_due(
            actor=self.admin, workspace_id=self.workspace, limit=1,
        )[0]
        self.store.finish(
            actor=self.admin, workspace_id=self.workspace,
            occurrence_id=occurrence.occurrence_id, lease_token=occurrence.lease_token,
            status="succeeded", result_bytes=b"private result",
        )
        base = f"/v1/workspaces/{self.workspace}/automation/recurring/{schedule['schedule_id']}"
        status, history = self.request("GET", base + "/occurrences", self.session.token)
        self.assertEqual(status, 200)
        self.assertNotIn("result_bytes", history["occurrences"][0])
        self.assertIn("result_sha256", history["occurrences"][0])
        status, audit = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring-audit",
            self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertIn("schedule.created", {row["action"] for row in audit["events"]})

    def test_cancel_endpoint_cancels_queued_occurrence_and_rejects_running(self):
        _, body = self.create()
        schedule = body["schedule"]
        manual = self.store.request_run_now(
            actor=self.admin, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="cancel-api",
        )
        path = (f"/v1/workspaces/{self.workspace}/automation/recurring/"
                f"occurrences/{manual['occurrence_id']}/cancel")
        status, response = self.request("POST", path, self.session.token, {})
        self.assertEqual(status, 200)
        self.assertEqual(response["occurrence"]["status"], "cancelled")
        self.now[0] = schedule["next_run_at"]
        running = self.store.claim_due(actor=self.admin, workspace_id=self.workspace)[0]
        running_path = (f"/v1/workspaces/{self.workspace}/automation/recurring/"
                        f"occurrences/{running.occurrence_id}/cancel")
        status, response = self.request("POST", running_path, self.session.token, {})
        self.assertEqual(status, 409)

    def test_retry_endpoint_queues_idempotent_failed_occurrence(self):
        _, body = self.create()
        schedule = body["schedule"]
        self.now[0] = schedule["next_run_at"]
        original = self.store.claim_due(actor=self.admin, workspace_id=self.workspace)[0]
        self.store.finish(
            actor=self.admin, workspace_id=self.workspace,
            occurrence_id=original.occurrence_id, lease_token=original.lease_token,
            status="failed", outcome_category="handler_failed",
        )
        path = (f"/v1/workspaces/{self.workspace}/automation/recurring/"
                f"occurrences/{original.occurrence_id}/retry")
        headers = [(b"idempotency-key", b"api-retry-1")]
        status, response = self.request("POST", path, self.session.token, {}, headers=headers)
        self.assertEqual(status, 202)
        self.assertEqual(response["occurrence"]["trigger_kind"], "retry")
        self.assertEqual(response["occurrence"]["retry_of"], original.occurrence_id)
        status, replay = self.request("POST", path, self.session.token, {}, headers=headers)
        self.assertEqual(status, 202)
        self.assertEqual(replay["occurrence"]["occurrence_id"],
                         response["occurrence"]["occurrence_id"])

    def test_retry_endpoint_requires_manager_and_idempotency_key(self):
        _, body = self.create()
        self.now[0] = body["schedule"]["next_run_at"]
        original = self.store.claim_due(actor=self.admin, workspace_id=self.workspace)[0]
        self.store.finish(
            actor=self.admin, workspace_id=self.workspace,
            occurrence_id=original.occurrence_id, lease_token=original.lease_token,
            status="failed", outcome_category="handler_failed",
        )
        path = (f"/v1/workspaces/{self.workspace}/automation/recurring/"
                f"occurrences/{original.occurrence_id}/retry")
        status, response = self.request("POST", path, self.session.token, {})
        self.assertEqual(status, 400)
        self.allowed = False
        status, response = self.request(
            "POST", path, self.session.token, {},
            headers=[(b"idempotency-key", b"api-retry-denied")],
        )
        self.assertEqual(status, 403)

    def test_stale_occurrence_endpoint_exposes_only_safe_lifecycle_metadata(self):
        _, body = self.create()
        self.now[0] = body["schedule"]["next_run_at"]
        occurrence = self.store.claim_due(
            actor=self.admin, workspace_id=self.workspace, lease_seconds=10,
        )[0]
        self.now[0] += 11
        path = f"/v1/workspaces/{self.workspace}/automation/recurring-stale"
        status, response = self.request("GET", path, self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(response["stale_occurrences"]), 1)
        row = response["stale_occurrences"][0]
        self.assertEqual(row["occurrence_id"], occurrence.occurrence_id)
        self.assertEqual(row["stale_seconds"], 1)
        self.assertNotIn("lease_token", row)
        self.assertNotIn("input_data", row)

    def test_stale_occurrence_endpoint_requires_workspace_read_permission(self):
        path = f"/v1/workspaces/{self.workspace}/automation/recurring-stale"
        status, response = self.request("GET", path)
        self.assertEqual(status, 401)
        self.allowed = False
        status, response = self.request("GET", path, self.session.token)
        self.assertEqual(status, 403)

    def test_dashboard_returns_safe_workspace_aggregates(self):
        _, body = self.create()
        schedule = body["schedule"]
        queued = self.store.request_run_now(
            actor=self.admin, workspace_id=self.workspace,
            schedule_id=schedule["schedule_id"], idempotency_key="dashboard-manual",
        )
        status, response = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring-dashboard",
            self.session.token,
        )
        self.assertEqual(status, 200)
        dashboard = response["dashboard"]
        self.assertEqual(dashboard["schedules"]["active"], 1)
        self.assertEqual(dashboard["occurrences"]["queued"], 1)
        self.assertEqual(dashboard["last_24_hours"]["policy_denied"], 0)
        self.assertNotIn(queued["occurrence_id"], str(dashboard))
        self.assertNotIn("input_data", str(dashboard))

    def test_dashboard_requires_authentication_and_workspace_read_permission(self):
        path = f"/v1/workspaces/{self.workspace}/automation/recurring-dashboard"
        status, body = self.request("GET", path)
        self.assertEqual(status, 401)
        self.allowed = False
        status, body = self.request("GET", path, self.session.token)
        self.assertEqual(status, 403)

    def test_missing_session_rejected(self):
        status, body = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/automation/recurring",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body, {"error": "authentication_required"})


if __name__ == "__main__":
    unittest.main()
