import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.mission_recovery import AuthenticatedMissionRecoveryAPI
from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_recovery_intelligence import MissionRecoveryIntelligence
from automation.mission_recovery_planning import MissionRecoveryPlanningEngine
from automation.mission_store import MissionStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService


class Downstream:
    async def __call__(self, scope, receive, send):
        await AuthenticatedMissionRecoveryAPI._respond(send, 404, {"error": "not_found"})


class MissionRecoveryAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.db"), password_iterations=100_000)
        self.user = self.auth.bootstrap_admin("recovery-owner", "a secure recovery password")
        self.session = self.auth.authenticate("recovery-owner", "a secure recovery password")
        owner = self.user.user_id
        self.workflow = WorkflowRunStore(str(root / "workflow.db"))
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor == owner and action in {"task:read"},
        )
        self.missions = MissionStore(
            self.workflow,
            authorize=lambda actor, action, mission: actor == owner and action in {"mission:create", "mission:read"},
        )
        self.missions.create(
            mission_id="api-recovery-mission", plan_id="api-recovery-plan",
            owner_id=owner, plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["provide analysis"],
            }]},
        )
        self.evidence = MissionEvidenceStore(self.missions, self.runtime)
        self.snapshot = self.evidence.capture(
            actor_id=owner, mission_id="api-recovery-mission",
            idempotency_key="api-recovery-snapshot-01",
        )
        self.diagnoses = MissionRecoveryIntelligence(
            self.missions, MissionOrchestrationService(self.missions, self.runtime),
            self.evidence,
            authorize=lambda actor, action, mission: actor == owner and action in {
                "mission:recovery:diagnose", "mission:recovery:read",
            },
        )
        self.planning = MissionRecoveryPlanningEngine(
            self.missions, self.diagnoses,
            authorize=lambda actor, action, mission: actor == owner and action in {
                "mission:recovery:plan", "mission:recovery:read",
            },
        )
        self.api = AuthenticatedMissionRecoveryAPI(
            Downstream(), self.auth, self.diagnoses, self.planning,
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

    def test_authenticated_diagnosis_and_plan_lifecycle(self):
        base = "/v1/missions/api-recovery-mission"
        status, _ = self.request(
            "POST", base + "/recovery-diagnoses",
            headers=[(b"idempotency-key", b"api-recovery-diagnosis-01")],
            payload={"snapshot_id": self.snapshot["snapshot_id"]},
        )
        self.assertEqual(status, 401)
        status, diagnosis = self.request(
            "POST", base + "/recovery-diagnoses", token=self.session.token,
            headers=[(b"idempotency-key", b"api-recovery-diagnosis-01")],
            payload={"snapshot_id": self.snapshot["snapshot_id"]},
        )
        self.assertEqual(status, 201)
        diagnosis_id = diagnosis["diagnosis_id"]
        status, replay = self.request(
            "POST", base + "/recovery-diagnoses", token=self.session.token,
            headers=[(b"idempotency-key", b"api-recovery-diagnosis-01")],
            payload={"snapshot_id": self.snapshot["snapshot_id"]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(replay["replayed"])
        status, plan = self.request(
            "POST", base + "/recovery-plans", token=self.session.token,
            headers=[(b"idempotency-key", b"api-recovery-plan-0001")],
            payload={"diagnosis_id": diagnosis_id},
        )
        self.assertEqual(status, 201)
        self.assertFalse(plan["plan"]["execution_started"])
        status, loaded = self.request(
            "GET", base + "/recovery-plans/" + plan["plan_id"], token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(loaded["plan_sha256"], plan["plan_sha256"])

    def test_strict_payload_and_wrong_mission_binding(self):
        base = "/v1/missions/api-recovery-mission"
        status, _ = self.request(
            "POST", base + "/recovery-diagnoses", token=self.session.token,
            headers=[(b"idempotency-key", b"api-recovery-diagnosis-02")],
            payload={"snapshot_id": self.snapshot["snapshot_id"], "owner_id": "forged"},
        )
        self.assertEqual(status, 400)
        status, diagnosis = self.request(
            "POST", base + "/recovery-diagnoses", token=self.session.token,
            headers=[(b"idempotency-key", b"api-recovery-diagnosis-03")],
            payload={},
        )
        self.assertEqual(status, 201)
        status, _ = self.request(
            "GET", "/v1/missions/wrong-mission/recovery-diagnoses/" + diagnosis["diagnosis_id"],
            token=self.session.token,
        )
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
