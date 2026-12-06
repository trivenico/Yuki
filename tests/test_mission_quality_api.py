import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.mission_quality import AuthenticatedMissionQualityAPI
from automation.mission_conflict_resolution import MissionConflictResolutionStore
from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_quality_gate import MissionQualityGateService
from automation.mission_review_store import MissionReviewStore
from automation.mission_store import MissionStore
from automation.specialist_result import SpecialistResult
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService


class Downstream:
    async def __call__(self, scope, receive, send):
        await AuthenticatedMissionQualityAPI._respond(send, 404, {"error": "not_found"})


class MissionQualityAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.db"), password_iterations=100_000)
        self.user = self.auth.bootstrap_admin("mission-owner", "a secure mission password")
        self.session = self.auth.authenticate("mission-owner", "a secure mission password")
        owner = self.user.user_id
        self.workflow = WorkflowRunStore(str(root / "workflow.db"))
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor == owner and action in {
                "task:read", "task:create", "task:claim", "task:complete",
            },
        )
        self.missions = MissionStore(
            self.workflow,
            authorize=lambda actor, action, resource: actor == owner and action in {
                "mission:create", "mission:read", "mission:task:link",
                "mission:task:complete",
            },
        )
        self.missions.create(
            mission_id="api-mission", plan_id="api-plan", owner_id=owner,
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["provide analysis"],
            }]},
        )
        task = self.workflow.create(
            idempotency_key="mission-api-task-01",
            workflow_name="agent-researcher-analysis",
            definition=[{"name": "analysis", "action": "emit", "argument": "source", "requires_approval": True}],
            owner_id=owner,
        )
        self.missions.link_task(
            mission_id="api-mission", owner_id=owner,
            subtask_id="research", task_id=task.run_id,
        )
        approved = self.workflow.approve(
            task.run_id, actor_id=owner, session_id="mission-api-session",
            expected_version=task.version,
        )
        claimed = self.workflow.claim_next(worker_id=owner, lease_seconds=60)
        self.workflow.transition_with_event(
            claimed.run_id, expected_version=claimed.version, to_state="succeeded",
            event_kind="task.completed", actor_id=owner,
            event_payload={"state_version": claimed.version + 1},
            expected_lease_owner=owner,
            result=SpecialistResult(
                specialist="researcher", output="A bounded finding.",
            ).to_payload(),
        )
        self.missions.mark_source_task_succeeded(
            owner_id=owner, mission_id="api-mission",
            subtask_id="research", task_id=approved.run_id,
        )
        self.evidence = MissionEvidenceStore(self.missions, self.runtime)
        self.reviews = MissionReviewStore(
            self.evidence,
            authorize=lambda actor, action, mission: actor == owner and action in {
                "mission:review:submit", "mission:review:read",
            },
            reviewer_authorized=lambda actor, mission, reviewer, snapshot: (
                actor == owner and reviewer == "independent-reviewer"
            ),
        )
        self.resolutions = MissionConflictResolutionStore(
            self.reviews,
            authorize=lambda actor, action, mission: actor == owner and action in {
                "mission:conflict:resolve", "mission:conflict:read",
            },
            human_authorized=lambda actor, mission, snapshot: actor == owner,
        )
        self.quality = MissionQualityGateService(
            self.evidence, self.reviews, self.resolutions,
        )
        self.api = AuthenticatedMissionQualityAPI(
            Downstream(), self.auth, self.evidence, self.quality,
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
            await self.api(
                {"type": "http", "method": method, "path": path, "headers": request_headers},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def test_capture_is_authenticated_idempotent_and_quality_is_read_only(self):
        base = "/v1/missions/api-mission/evidence-snapshots"
        status, _ = self.request(
            "POST", base, headers=[(b"idempotency-key", b"mission-api-capture-01")],
        )
        self.assertEqual(status, 401)
        status, created = self.request(
            "POST", base, token=self.session.token,
            headers=[(b"idempotency-key", b"mission-api-capture-01")],
        )
        self.assertEqual(status, 201)
        snapshot_id = created["snapshot_id"]
        self.assertEqual(created["status"], "complete")
        status, replay = self.request(
            "POST", base, token=self.session.token,
            headers=[(b"idempotency-key", b"mission-api-capture-01")],
        )
        self.assertEqual(status, 200)
        self.assertTrue(replay["replayed"])
        status, snapshot = self.request(
            "GET", base + "/" + snapshot_id, token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["evidence"]["snapshot"]["findings"][0]["output"], "A bounded finding.")
        status, report = self.request(
            "GET", base + "/" + snapshot_id + "/quality", token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            report["quality_gate"]["quality_gate_status"], "awaiting_independent_review",
        )
        self.assertFalse(report["quality_gate"]["approval_granted"])
        self.assertFalse(report["quality_gate"]["mission_accepted"])

    def test_invalid_payload_and_wrong_mission_binding_are_rejected(self):
        base = "/v1/missions/api-mission/evidence-snapshots"
        status, _ = self.request(
            "POST", base, token=self.session.token, payload={"owner_id": "forged"},
            headers=[(b"idempotency-key", b"mission-api-capture-02")],
        )
        self.assertEqual(status, 400)
        status, created = self.request(
            "POST", base, token=self.session.token,
            headers=[(b"idempotency-key", b"mission-api-capture-03")],
        )
        self.assertEqual(status, 201)
        status, response = self.request(
            "GET", "/v1/missions/other-mission/evidence-snapshots/"
            + created["snapshot_id"] + "/quality", token=self.session.token,
        )
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
