import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from api.mission_cycles import AuthenticatedMissionCycleAPI
from automation.mission_cycle_ledger import MissionCycleLedger
from automation.mission_cycle_notification_outbox import MissionCycleNotificationOutbox
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService


class Downstream:
    async def __call__(self, scope, receive, send):
        await AuthenticatedMissionCycleAPI._respond(send, 404, {"error": "not_found"})


class MissionCycleAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "auth.db")
        self.auth = BuiltInAuthService(db, password_iterations=100_000)
        self.user = self.auth.bootstrap_admin("cycle-owner", "a secure cycle password")
        self.session = self.auth.authenticate("cycle-owner", "a secure cycle password")
        store = WorkflowRunStore(db)
        self.ledger = MissionCycleLedger(
            store,
            authorize=lambda actor, action, mission: actor == self.user.user_id and action in {
                "mission:cycle:start", "mission:cycle:read", "mission:cycle:recover", "mission:cycle:write",
            },
        )
        self.outbox_calls = []
        self.outbox = MissionCycleNotificationOutbox(
            database_path=db,
            authorize=lambda owner, action, mission: owner == self.user.user_id and action in {
                "mission:cycle:read", "mission:cycle:write",
            },
            destinations_for_mission=lambda owner, mission: [
                {"destination_id": "test-email", "channel": "email"},
            ],
            deliver=lambda destination, channel, payload, key: self.outbox_calls.append((destination, payload, key)) is None,
            clock=lambda: 100,
        )
        self.api = AuthenticatedMissionCycleAPI(
            Downstream(), self.auth, self.ledger,
            resolve_owner=lambda user, mission: user.user_id,
            notification_outbox=self.outbox,
        )

    def request(self, method, path, *, token=None, headers=(), payload=None):
        async def run():
            sent, received = [], False
            body = json.dumps(payload).encode() if payload is not None else b""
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
                request_headers.append((b"authorization", ("Bearer " + token).encode()))
            parsed = urlsplit(path)
            await self.api(
                {"type": "http", "method": method, "path": parsed.path,
                 "query_string": parsed.query.encode("ascii"), "headers": request_headers},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def test_authenticated_create_read_and_recover_without_execution(self):
        base = "/v1/missions/cycle-api-mission"
        status, _ = self.request(
            "POST", base + "/cycles",
            headers=[(b"idempotency-key", b"cycle-api-idem-001")],
            payload={"max_tasks": 3},
        )
        self.assertEqual(status, 401)
        status, created = self.request(
            "POST", base + "/cycles", token=self.session.token,
            headers=[(b"idempotency-key", b"cycle-api-idem-001")],
            payload={"max_tasks": 3},
        )
        self.assertEqual(status, 201)
        cycle = created["cycle"]
        self.assertFalse(cycle["execution_claimed"])
        status, loaded = self.request(
            "GET", base + "/cycles/" + cycle["cycle_id"], token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(loaded["cycle"]["cycle_id"], cycle["cycle_id"])
        status, recovered = self.request(
            "POST", base + "/cycles/recover", token=self.session.token,
            payload={"heartbeat_before": "2999-01-01T00:00:00+00:00", "max_rows": 5},
        )
        self.assertEqual(status, 200)
        self.assertEqual(recovered["resumed"], 0)
        self.assertEqual(recovered["interrupted"][0]["status"], "interrupted")

    def test_dashboard_history_and_summary_are_read_only(self):
        base = "/v1/missions/cycle-api-mission/cycles"
        status, created = self.request(
            "POST", base, token=self.session.token,
            headers=[(b"idempotency-key", b"cycle-api-dash-001")],
            payload={"max_tasks": 2},
        )
        self.assertEqual(status, 201)
        status, history = self.request("GET", base + "?limit=10", token=self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(history["items"]), 1)
        self.assertFalse(history["items"][0]["execution_claimed"])
        status, summary = self.request("GET", base + "/summary", token=self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(summary["summary"]["total_cycles"], 1)
        self.assertEqual(summary["summary"]["running_cycles"], 1)
        self.assertEqual(summary["summary"]["automatic_replay"], False)

    def test_dashboard_rejects_malformed_pagination(self):
        status, _ = self.request(
            "GET", "/v1/missions/cycle-api-mission/cycles?limit=1&limit=2",
            token=self.session.token,
        )
        self.assertEqual(status, 400)

    def test_authenticated_cycle_event_history(self):
        base = "/v1/missions/cycle-api-mission/cycles"
        status, created = self.request("POST", base, token=self.session.token, headers=[(b"idempotency-key", b"cycle-api-events-001")], payload={"max_tasks": 2})
        self.assertEqual(status, 201)
        cycle_id = created["cycle"]["cycle_id"]
        self.ledger.claim_execution(owner_id=self.user.user_id, mission_id="cycle-api-mission", cycle_id=cycle_id)
        status, events = self.request("GET", base + "/" + cycle_id + "/events?limit=10", token=self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual([item["event_type"] for item in events["items"]], ["execution_claimed", "cycle_started"])
        status, _ = self.request("GET", base + "/" + cycle_id + "/events?limit=101", token=self.session.token)
        self.assertEqual(status, 400)

    def test_authenticated_alert_evaluation_listing_and_acknowledgement(self):
        base = "/v1/missions/cycle-api-mission/cycles"
        status, created = self.request("POST", base, token=self.session.token, headers=[(b"idempotency-key", b"cycle-api-alert-001")], payload={"max_tasks": 1})
        self.assertEqual(status, 201)
        cycle_id = created["cycle"]["cycle_id"]
        self.ledger.finish(owner_id=self.user.user_id, mission_id="cycle-api-mission", cycle_id=cycle_id, status="failed", report={"ok": False}, error_code="worker_failed")
        status, evaluated = self.request("POST", base + "/alerts/evaluate", token=self.session.token, payload={"failure_threshold": 1})
        self.assertEqual(status, 200)
        self.assertEqual(evaluated["opened"], 1)
        status, listing = self.request("GET", base + "/alerts", token=self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(listing["alerts"][0]["status"], "active")
        alert_id = listing["alerts"][0]["alert_id"]
        status, ack = self.request("POST", base + "/alerts/" + alert_id + "/ack", token=self.session.token, payload={})
        self.assertEqual(status, 200)
        self.assertEqual(ack["alert"]["status"], "acknowledged")
        status, history = self.request("GET", base + "/alert-events", token=self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual([e["transition"] for e in history["items"]], ["acknowledged", "opened"])

    def test_authenticated_notification_enqueue_list_and_dispatch(self):
        base = "/v1/missions/cycle-api-mission/cycles"
        status, created = self.request(
            "POST", base, token=self.session.token,
            headers=[(b"idempotency-key", b"cycle-api-notify-001")],
            payload={"max_tasks": 1},
        )
        self.assertEqual(status, 201)
        self.ledger.finish(
            owner_id=self.user.user_id, mission_id="cycle-api-mission",
            cycle_id=created["cycle"]["cycle_id"], status="failed",
            report={"private": "must not be notified"}, error_code="worker_failed",
        )
        status, _ = self.request(
            "POST", base + "/alerts/evaluate", token=self.session.token,
            payload={"failure_threshold": 1},
        )
        self.assertEqual(status, 200)
        status, events = self.request("GET", base + "/alert-events", token=self.session.token)
        self.assertEqual(status, 200)
        event_id = events["items"][0]["event_id"]
        status, queued = self.request(
            "POST", base + "/alerts/notifications/enqueue", token=self.session.token,
            payload={"event_ids": [event_id]},
        )
        self.assertEqual(status, 202)
        self.assertEqual(queued["queued"], 0)  # alert transition already atomically enqueued
        status, deliveries = self.request(
            "GET", base + "/alerts/notifications?limit=10", token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(deliveries["deliveries"][0]["status"], "pending")
        self.assertNotIn("private", json.dumps(deliveries))
        status, dispatched = self.request(
            "POST", base + "/alerts/notifications/dispatch", token=self.session.token,
            payload={"limit": 5},
        )
        self.assertEqual(status, 200)
        self.assertEqual(dispatched["delivered"], 1)

    def test_notification_routes_fail_closed_when_outbox_unconfigured(self):
        self.api = AuthenticatedMissionCycleAPI(
            Downstream(), self.auth, self.ledger,
            resolve_owner=lambda user, mission: user.user_id,
        )
        status, result = self.request(
            "GET", "/v1/missions/cycle-api-mission/cycles/alerts/notifications",
            token=self.session.token,
        )
        self.assertEqual(status, 503)
        self.assertEqual(result["error"], "notification_delivery_unconfigured")

    def test_strict_payload_and_invalid_owner_mapping(self):
        base = "/v1/missions/cycle-api-mission/cycles"
        status, _ = self.request(
            "POST", base, token=self.session.token,
            headers=[(b"idempotency-key", b"cycle-api-idem-002")],
            payload={"max_tasks": 1, "owner_id": "forged"},
        )
        self.assertEqual(status, 400)
        denied = AuthenticatedMissionCycleAPI(
            Downstream(), self.auth, self.ledger, resolve_owner=lambda user, mission: "",
        )
        self.api = denied
        status, _ = self.request(
            "POST", base, token=self.session.token,
            headers=[(b"idempotency-key", b"cycle-api-idem-003")],
            payload={"max_tasks": 1},
        )
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
