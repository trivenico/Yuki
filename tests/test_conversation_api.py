import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path

from api.conversations import YukiConversationAPI
from core.auth import BuiltInAuthService
from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from learning.control_plane import LearningControlPlane
from learning.improvement_proposals import ImprovementProposalStore
from learning.proposal_review import ProposalReviewEngine
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.delegation_loop import DelegationLoop
from automation.task_runtime import TaskRuntime
from automation.mission_proposals import MissionProposalStore
from automation.mission_materializer import MissionMaterializer
from automation.mission_intelligence import MissionDraft
from automation.independent_review_reconciliation import IndependentReviewReconciler
from automation.independent_review_successors import ReviewSuccessorProposalStore
from automation.successor_review_materializer import SuccessorReviewMaterializer
from automation.workflow_store import WorkflowRunStore
from automation.worker_health_store import WorkerHealthEventStore


class _NoApprovals:
    def authorize_tool(self, name):
        return False


class ConversationAPITests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.user = self.auth.bootstrap_admin("admin-user", "a-secure-test-password")
        self.issued = self.auth.authenticate("admin-user", "a-secure-test-password")

        def model(**kwargs):
            return {"text": "Hello from Yuki", "tool_calls": {"tool_calls": []}}

        protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
        loop = AgentExecutionLoop(model, protocol, stream_model=lambda **kwargs: iter([{'type': 'text_delta', 'text': 'Hello '}, {'type': 'text_delta', 'text': 'from Yuki'}]))
        service = ConversationService(ConversationStore(root / "conversations.sqlite"), loop)
        self.proposals = ImprovementProposalStore(root / "proposals.json")
        proposal = self.proposals.generate({
            "contains_conversation_content": False,
            "by_task_type": {"coding": {"success": 2, "failure": 4, "partial": 0, "user_corrected": 0}},
        })[0]
        self.reviews = ProposalReviewEngine(
            root / "reviews.json", self.proposals,
            authorize=lambda reviewer, role, packet: reviewer == "reviewer-" + role,
        )
        self.packet = self.reviews.create_packet(proposal.proposal_id)
        self.learning_control = LearningControlPlane(
            root / "learning-control.json",
            authorize=lambda actor, action: actor == self.user.user_id and action in {
                "learning:read", "learning:pause", "learning:resume", "learning:dismiss",
            },
        )
        self.app = YukiConversationAPI(
            self.auth, service, learning_control=self.learning_control,
            improvement_proposals=self.proposals, proposal_reviews=self.reviews,
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def request(self, method, path, payload=None, token=None, query=b""):
        async def run():
            body = json.dumps(payload).encode() if payload is not None else b""
            sent = False
            messages = []
            async def receive():
                nonlocal sent
                if sent:
                    return {"type": "http.disconnect"}
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                messages.append(message)
            headers = []
            if token:
                headers.append((b"authorization", f"Bearer {token}".encode()))
            scope = {
                "type": "http", "method": method, "path": path,
                "headers": headers, "query_string": query,
            }
            await self.app(scope, receive, send)
            status = messages[0]["status"]
            data = json.loads(messages[1]["body"])
            response_headers = dict(messages[0]["headers"])
            return status, data, response_headers
        return asyncio.run(run())

    def test_authenticated_agent_plan_endpoint_returns_owner_scoped_verification_activity(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "workflow.sqlite")),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        coordinator = SpecialistAgentCoordinator(
            runtime, str(root / "agent-plans.sqlite"),
            [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"agent:plan", "agent:read", "agent:dispatch"}
            ),
        )
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-agent-plan",
            subtasks=[SubtaskSpec("collect", "Collect public sources", ("research",))],
        )
        self.app.agent_coordinator = coordinator

        status, data, _ = self.request(
            "GET", "/v1/agent-plans/" + plan.plan_id, token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["plan"]["plan_id"], plan.plan_id)
        self.assertEqual(data["plan"]["subtasks"][0]["subtask_id"], "collect")
        self.assertEqual(data["plan"]["subtasks"][0]["verification_status"], "unverified")
        self.assertIsNone(data["plan"]["subtasks"][0]["verification_report"])

        self.auth.create_account("regular-user", "a-secure-user-password")
        regular = self.auth.authenticate("regular-user", "a-secure-user-password")
        status, data, _ = self.request(
            "GET", "/v1/agent-plans/" + plan.plan_id, token=regular.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"], "agent_plan_forbidden")

    def test_agent_plan_list_endpoint_returns_only_authenticated_owner_plans(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "workflow-list.sqlite")),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        coordinator = SpecialistAgentCoordinator(
            runtime, str(root / "agent-plans-list.sqlite"),
            [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: actor == self.user.user_id and action in {"agent:plan", "agent:read", "agent:dispatch"},
        )
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-agent-plan-list",
            subtasks=[SubtaskSpec("collect", "Collect sources", ("research",))],
        )
        self.app.agent_coordinator = coordinator
        status, data, _ = self.request("GET", "/v1/agent-plans", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual([item["plan_id"] for item in data["plans"]], [plan.plan_id])
        self.auth.create_account("list-other", "a-secure-user-password")
        other = self.auth.authenticate("list-other", "a-secure-user-password")
        status, data, _ = self.request("GET", "/v1/agent-plans", token=other.token)
        self.assertEqual(status, 403)
        self.assertEqual(data["plans"] if "plans" in data else [], [])

    def test_agent_plan_cancel_requires_confirmation_and_cancels_pending_work(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "workflow-cancel.sqlite")),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        coordinator = SpecialistAgentCoordinator(
            runtime, str(root / "agent-plans-cancel.sqlite"),
            [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {
                    "agent:plan", "agent:read", "agent:cancel",
                }
            ),
        )
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-agent-plan-cancel",
            subtasks=[SubtaskSpec("collect", "Collect public sources", ("research",))],
        )
        self.app.agent_coordinator = coordinator
        path = f"/v1/agent-plans/{plan.plan_id}/cancel"
        status, data, _ = self.request("POST", path, {}, self.issued.token)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_required")
        status, data, _ = self.request(
            "POST", path, {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["cancelled"])
        self.assertFalse(data["dispatched"])
        self.assertEqual(data["plan"]["subtasks"][0]["status"], "cancelled")
        self.assertIsNone(data["plan"]["subtasks"][0]["task_id"])

    def test_agent_plan_cancel_is_owner_scoped_and_permission_gated(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "workflow-cancel-owner.sqlite")),
            authorize=lambda actor, action, resource: True,
        )
        coordinator = SpecialistAgentCoordinator(
            runtime, str(root / "agent-plans-cancel-owner.sqlite"),
            [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"agent:plan", "agent:read", "agent:dispatch"}
            ),
        )
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-agent-plan-cancel-owner",
            subtasks=[SubtaskSpec("collect", "Collect sources", ("research",))],
        )
        self.app.agent_coordinator = coordinator
        path = f"/v1/agent-plans/{plan.plan_id}/cancel"
        status, data, _ = self.request(
            "POST", path, {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"], "agent_plan_cancel_forbidden")
        self.auth.create_account("cancel-other", "a-secure-user-password")
        other = self.auth.authenticate("cancel-other", "a-secure-user-password")
        status, data, _ = self.request(
            "POST", path, {"confirm": True}, other.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(coordinator.get_plan(
            actor_id=self.user.user_id, plan_id=plan.plan_id,
        ).subtasks[0].status, "pending")

    def test_explicit_plan_execution_stops_for_task_approval_without_running_worker(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "workflow-execute.sqlite")),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        coordinator = SpecialistAgentCoordinator(
            runtime, str(root / "agent-plans-execute.sqlite"),
            [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {
                    "agent:plan", "agent:read", "agent:dispatch",
                }
            ),
        )
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-agent-plan-execute",
            subtasks=[SubtaskSpec(
                "collect", "Collect public sources", ("research",),
                requires_approval=True,
            )],
        )
        class Worker:
            called = False
            def run_concurrently(self, **kwargs):
                self.called = True
                return []
        worker = Worker()
        self.app.agent_coordinator = coordinator
        self.app.delegation_loop = DelegationLoop(coordinator, worker)
        path = f"/v1/agent-plans/{plan.plan_id}/execute"
        status, data, _ = self.request("POST", path, {}, self.issued.token)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_required")
        status, data, _ = self.request(
            "POST", path, {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["stop_reason"], "awaiting_approval")
        self.assertTrue(data["execution_requested"])
        self.assertFalse(data["completed"])
        self.assertFalse(worker.called)
        self.assertEqual(data["plan"]["subtasks"][0]["status"], "queued")
        self.assertTrue(data["plan"]["subtasks"][0]["requires_approval"])
        self.assertIsNotNone(data["plan"]["subtasks"][0]["task_id"])

    def test_plan_execution_requires_configured_loop_and_dispatch_permission(self):
        status, data, _ = self.request(
            "POST", "/v1/agent-plans/12345678-1234-1234-1234-123456789012/execute",
            {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 503)
        self.assertEqual(data["error"], "delegation_execution_unavailable")

    def test_task_approval_is_version_bound_session_scoped_and_does_not_dispatch(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "workflow-task-approve.sqlite")),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        coordinator = SpecialistAgentCoordinator(
            runtime, str(root / "agent-plans-task-approve.sqlite"),
            [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {
                    "agent:plan", "agent:read", "agent:dispatch",
                }
            ),
        )
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-task-approve",
            subtasks=[SubtaskSpec(
                "collect", "Collect public sources", ("research",),
                requires_approval=True,
            )],
        )
        class Worker:
            called = False
            def run_concurrently(self, **kwargs):
                self.called = True
                return []
        worker = Worker()
        self.app.agent_coordinator = coordinator
        self.app.delegation_loop = DelegationLoop(coordinator, worker)
        execute_path = f"/v1/agent-plans/{plan.plan_id}/execute"
        status, data, _ = self.request(
            "POST", execute_path, {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["stop_reason"], "awaiting_approval")
        pending = coordinator.get_plan(
            actor_id=self.user.user_id, plan_id=plan.plan_id,
        ).subtasks[0]
        task = runtime.get(actor_id=self.user.user_id, task_id=pending.task_id)
        approve_path = f"/v1/agent-plans/{plan.plan_id}/subtasks/collect/approve"
        status, data, _ = self.request(
            "POST", approve_path,
            {"confirm": True, "expected_version": task.version - 1},
            self.issued.token,
        )
        self.assertEqual(status, 409)
        status, data, _ = self.request(
            "POST", approve_path,
            {"confirm": True, "expected_version": task.version},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["approved"])
        self.assertTrue(data["session_bound"])
        self.assertFalse(data["dispatched"])
        self.assertEqual(data["task"]["state"], "queued")
        self.assertFalse(worker.called)

    def test_task_approval_requires_exact_confirmation_and_expected_version(self):
        status, data, _ = self.request(
            "POST",
            "/v1/agent-plans/12345678-1234-1234-1234-123456789012/subtasks/collect/approve",
            {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_required")

    def test_agent_plan_endpoint_reports_unconfigured_host(self):
        status, data, _ = self.request(
            "GET", "/v1/agent-plans/12345678-1234-1234-1234-123456789012",
            token=self.issued.token,
        )
        self.assertEqual(status, 503)
        self.assertEqual(data["error"], "agent_coordination_unavailable")

    def test_learning_control_center_lists_safe_proposal_and_review_summaries(self):
        status, control, _ = self.request("GET", "/v1/learning/control", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertTrue(control["paused"])
        status, proposals, _ = self.request("GET", "/v1/learning/proposals", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(proposals["proposals"]), 1)
        self.assertNotIn("prompt", proposals["proposals"][0])
        status, reviews, _ = self.request("GET", "/v1/learning/reviews", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual(reviews["reviews"][0]["packet_id"], self.packet.packet_id)

    def test_admin_can_dismiss_proposal_with_explicit_confirmation(self):
        proposal = self.proposals.list_proposals()[0]
        path = "/v1/learning/proposals/" + proposal.proposal_id + "/dismiss"
        status, data, _ = self.request("POST", path, {}, self.issued.token)
        self.assertEqual(status, 400)
        status, data, _ = self.request("POST", path, {"confirm": True}, self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["proposal"]["status"], "dismissed")

    def test_learning_pause_and_resume_require_explicit_admin_confirmation(self):
        status, data, _ = self.request("POST", "/v1/learning/resume", {}, self.issued.token)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_required")
        status, data, _ = self.request("POST", "/v1/learning/resume", {"confirm": True}, self.issued.token)
        self.assertEqual(status, 200)
        self.assertFalse(data["paused"])
        status, data, _ = self.request("POST", "/v1/learning/pause", {"confirm": True}, self.issued.token)
        self.assertEqual(status, 200)
        self.assertTrue(data["paused"])

    def test_regular_user_cannot_read_or_change_learning_controls(self):
        self.auth.create_account("regular-user", "a-secure-user-password")
        session = self.auth.authenticate("regular-user", "a-secure-user-password")
        for method, path, payload in (
            ("GET", "/v1/learning/control", None),
            ("GET", "/v1/learning/proposals", None),
            ("GET", "/v1/learning/reviews", None),
            ("POST", "/v1/learning/pause", {"confirm": True}),
            ("POST", "/v1/learning/resume", {"confirm": True}),
        ):
            with self.subTest(path=path, method=method):
                status, data, _ = self.request(method, path, payload, session.token)
                self.assertEqual(status, 403)
                self.assertEqual(data["error"], "administrator_required")

    def test_learning_control_policy_denial_is_forbidden_not_internal_error(self):
        self.app.learning_control = LearningControlPlane(
            Path(self.tempdir.name) / "denied-learning-control.json",
            authorize=lambda actor, action: False,
        )
        status, data, _ = self.request("GET", "/v1/learning/control", token=self.issued.token)
        self.assertEqual(status, 403)
        self.assertEqual(data["error"], "learning_control_forbidden")
        status, data, _ = self.request(
            "POST", "/v1/learning/pause", {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"], "learning_control_forbidden")
        for method, path, payload in (
            ("GET", "/v1/learning/proposals", None),
            ("GET", "/v1/learning/reviews", None),
            ("POST", "/v1/learning/proposals/" + self.proposals.list_proposals()[0].proposal_id + "/dismiss",
             {"confirm": True}),
        ):
            status, data, _ = self.request(method, path, payload, self.issued.token)
            self.assertEqual(status, 403)
            self.assertEqual(data["error"], "learning_control_forbidden")

    def test_learning_endpoints_report_unconfigured_host(self):
        self.app.learning_control = None
        self.app.improvement_proposals = None
        self.app.proposal_reviews = None
        for method, path, payload in (
            ("GET", "/v1/learning/control", None),
            ("GET", "/v1/learning/proposals", None),
            ("GET", "/v1/learning/reviews", None),
            ("POST", "/v1/learning/pause", {"confirm": True}),
        ):
            status, data, _ = self.request(method, path, payload, self.issued.token)
            self.assertEqual(status, 503)
            self.assertEqual(data["error"], "learning_control_unavailable")

    def test_provider_catalog_requires_authentication_and_projects_safe_fields(self):
        self.app.provider_catalog = lambda: [{
            "name": "openai", "label": "OpenAI", "implemented": True,
            "ready": True, "privacy": "cloud_provider",
            "configured_model": "gpt-4.1-mini", "credential_configured": True,
            "selected": True, "status": "api_key_and_model_configured",
            "key_env": "OPENAI_API_KEY", "secret": "must-never-leak",
            "endpoint": "https://private.example",
        }]
        status, data, _ = self.request("GET", "/v1/providers")
        self.assertEqual(status, 401)
        status, data, _ = self.request("GET", "/v1/providers", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["providers"][0]["name"], "openai")
        self.assertTrue(data["providers"][0]["credential_configured"])
        self.assertNotIn("secret", data["providers"][0])
        self.assertNotIn("key_env", data["providers"][0])
        self.assertNotIn("endpoint", data["providers"][0])

    def test_provider_catalog_failure_is_generic(self):
        self.app.provider_catalog = lambda: (_ for _ in ()).throw(RuntimeError("private details"))
        status, data, _ = self.request("GET", "/v1/providers", token=self.issued.token)
        self.assertEqual(status, 500)
        self.assertEqual(data, {"error": "provider_catalog_unavailable"})

    def test_authenticated_identity_endpoint_returns_role(self):
        status, data, _ = self.request("GET", "/v1/auth/me", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["role"], "admin")
        self.assertEqual(data["user"]["username"], "admin-user")

    def test_provider_selection_requires_admin_and_explicit_scope_confirmation(self):
        calls = []
        self.app.provider_catalog = lambda: [
            {"name": "ollama", "privacy": "local_runtime", "implemented": True, "ready": True}
        ]
        self.app.provider_selector = lambda name: calls.append(name) or {
            "name": name, "label": "Ollama", "selected": True, "ready": True,
            "privacy": "local_runtime",
        }
        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "ollama", "confirm_global": True, "confirm_cloud": False},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["provider"]["name"], "ollama")
        self.assertEqual(calls, ["ollama"])

        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "ollama"}, self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_required")
        self.assertEqual(calls, ["ollama"])

    def test_non_admin_cannot_change_server_wide_provider(self):
        self.app.provider_selector = lambda name: self.fail("selector must not be called")
        self.auth.create_account("regular-user", "a-secure-user-password")
        session = self.auth.authenticate("regular-user", "a-secure-user-password")
        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "ollama", "confirm_global": True, "confirm_cloud": False},
            session.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"], "administrator_required")

    def test_cloud_provider_selection_requires_cloud_consent(self):
        calls = []
        self.app.provider_catalog = lambda: [
            {"name": "openai", "privacy": "cloud_provider", "implemented": True, "ready": True}
        ]
        self.app.provider_selector = lambda name: calls.append(name) or {"name": name}
        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "openai", "confirm_global": True, "confirm_cloud": False},
            self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "cloud_consent_required")
        self.assertEqual(calls, [])

    def test_non_loopback_ollama_endpoint_requires_cloud_consent(self):
        calls = []
        self.app.provider_catalog = lambda: [
            {"name": "ollama", "privacy": "local_or_configured_endpoint",
             "implemented": True, "ready": True}
        ]
        self.app.provider_selector = lambda name: calls.append(name) or {"name": name}
        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "ollama", "confirm_global": True, "confirm_cloud": False},
            self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "cloud_consent_required")
        self.assertEqual(calls, [])

    def test_owner_confirmed_independent_review_reconciliation_endpoint(self):
        reconciler = object.__new__(IndependentReviewReconciler)
        calls = []
        reconciler.reconcile = lambda **kwargs: (
            calls.append(kwargs) or {
                "plan_id": "plan-123", "subtask_id": "research",
                "review_id": kwargs["review_id"],
                "decision_digest": "a" * 64,
                "semantic_review_status": "verified",
                "verification_status": "verified",
                "mission_verified": True,
                "read_only": False, "dispatched": False,
            }
        )
        self.app.independent_review_reconciler = reconciler
        path = "/v1/independent-reviews/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/reconcile"

        status, data, _ = self.request("POST", path, {"confirm": False}, token=self.issued.token)
        self.assertEqual(status, 400)
        self.assertEqual(calls, [])

        status, data, _ = self.request("POST", path, {"confirm": True})
        self.assertEqual(status, 401)
        self.assertEqual(calls, [])

        status, data, _ = self.request(
            "POST", path, {"confirm": True}, token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["reconciled"])
        self.assertFalse(data["dispatched"])
        self.assertEqual(calls, [{"actor_id": self.user.user_id, "review_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}])

    def test_independent_review_reconciliation_unavailable_is_not_silent(self):
        status, data, _ = self.request(
            "POST", "/v1/independent-reviews/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/reconcile",
            {"confirm": True}, token=self.issued.token,
        )
        self.assertEqual(status, 503)
        self.assertEqual(data["error"], "independent_review_reconciliation_unavailable")

    def test_login_create_send_history_and_logout(self):
        status, data, headers = self.request(
            "POST", "/v1/auth/login",
            {"username": "admin-user", "password": "a-secure-test-password"},
        )
        self.assertEqual(status, 200)
        token = data["access_token"]
        self.assertEqual(headers[b"cache-control"], b"no-store")

        status, conversation, _ = self.request(
            "POST", "/v1/conversations", {"title": "API test"}, token
        )
        self.assertEqual(status, 201)
        cid = conversation["conversation_id"]

        status, reply, _ = self.request(
            "POST", f"/v1/conversations/{cid}/messages",
            {"content": "Hello", "request_id": "api-request-1", "expected_version": 0},
            token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(reply["answer"], "Hello from Yuki")

        status, history, _ = self.request("GET", f"/v1/conversations/{cid}/messages", token=token)
        self.assertEqual(status, 200)
        self.assertEqual([item["role"] for item in history["messages"]], ["user", "assistant"])

        status, _, _ = self.request("POST", "/v1/auth/logout", token=token)
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", "/v1/conversations", token=token)
        self.assertEqual(status, 401)

    def test_unauthenticated_and_forged_owner_fields_are_rejected(self):
        status, _, _ = self.request("GET", "/v1/conversations")
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "POST", "/v1/conversations",
            {"title": "Not allowed", "owner_id": "victim"},
            self.issued.token,
        )
        self.assertEqual(status, 400)

    def test_agent_plan_list_endpoint_is_authenticated_and_owner_scoped(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "workflow-list.sqlite")),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        coordinator = SpecialistAgentCoordinator(
            runtime, str(root / "agent-plans-list.sqlite"),
            [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"agent:plan", "agent:read"}
            ),
        )
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-agent-plan-list",
            subtasks=[SubtaskSpec("collect", "Collect sources", ("research",))],
        )
        self.app.agent_coordinator = coordinator
        status, data, _ = self.request("GET", "/v1/agent-plans", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual([item["plan_id"] for item in data["plans"]], [plan.plan_id])

        self.auth.create_account("mission-other-user", "a-secure-user-password")
        other = self.auth.authenticate("mission-other-user", "a-secure-user-password")
        status, data, _ = self.request("GET", "/v1/agent-plans", token=other.token)
        self.assertEqual(status, 403)
        self.assertEqual(data["error"], "agent_plan_forbidden")

    def test_agent_plan_reconcile_requires_confirmation_and_never_dispatches(self):
        coordinator = self._mission_test_coordinator()
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-mission-reconcile",
            subtasks=[SubtaskSpec("collect", "Collect public sources", ("research",))],
        )
        self.app.agent_coordinator = coordinator
        path = f"/v1/agent-plans/{plan.plan_id}/reconcile"
        status, data, _ = self.request("POST", path, {}, self.issued.token)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_required")
        status, data, _ = self.request(
            "POST", path, {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["reconciled"])
        self.assertFalse(data["dispatched"])
        self.assertFalse(data["retried"])
        self.assertEqual(data["plan"]["subtasks"][0]["status"], "pending")

    def test_agent_plan_overview_endpoint_is_authenticated_and_read_only(self):
        coordinator = self._mission_test_coordinator()
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-mission-overview",
            subtasks=[SubtaskSpec("collect", "Private overview objective", ("research",))],
        )
        coordinator.advance(actor_id=self.user.user_id, plan_id=plan.plan_id)
        self.app.agent_coordinator = coordinator
        status, data, _ = self.request(
            "GET", "/v1/agent-plans/overview", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["read_only"])
        self.assertFalse(data["dispatched"])
        self.assertEqual(data["attention"][0]["reason_code"], "approval_required")
        self.assertNotIn("Private overview objective", repr(data))

    def test_specialist_operations_endpoint_is_authenticated_and_owner_scoped(self):
        coordinator = self._mission_test_coordinator()
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-specialist-operations",
            subtasks=[SubtaskSpec("collect", "Private specialist workload", ("research",))],
        )
        coordinator.advance(actor_id=self.user.user_id, plan_id=plan.plan_id)
        self.app.agent_coordinator = coordinator
        status, data, _ = self.request(
            "GET", "/v1/specialists/operations", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["read_only"])
        self.assertFalse(data["dispatched"])
        researcher = next(item for item in data["specialists"] if item["agent_id"] == "researcher")
        self.assertEqual(researcher["workload"]["waiting_approval"], 1)
        self.assertIsNone(researcher["performance"]["completion_success_rate"])
        self.assertIsNone(researcher["performance"]["evidence_verification_rate"])
        self.assertNotIn("Private specialist workload", repr(data))

        status, _, _ = self.request("GET", "/v1/specialists/operations")
        self.assertEqual(status, 401)

    def test_independent_reviewer_preview_endpoint_is_authenticated_and_read_only(self):
        coordinator = self._mission_test_coordinator()
        coordinator.agents["reviewer"] = SpecialistAgent(
            "reviewer", "Independent Reviewer", frozenset({"review", "verification"}), "emit",
        )
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-independent-reviewer",
            subtasks=(SubtaskSpec("research", "Private output description", ("research",), requires_approval=False),),
        )
        with coordinator._connect() as db:
            db.execute(
                "UPDATE agent_plan_subtasks SET status='succeeded', task_id='completed-task' WHERE plan_id=? AND subtask_id=?",
                (plan.plan_id, "research"),
            )
        self.app.agent_coordinator = coordinator
        status, data, _ = self.request(
            "GET", f"/v1/agent-plans/{plan.plan_id}/reviewers", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["reviewers"][0]["recommended_reviewer_id"], "reviewer")
        self.assertTrue(data["read_only"])
        self.assertFalse(data["review_tasks_created"])
        self.assertFalse(data["assignment_changed"])
        self.assertFalse(data["dispatched"])
        self.assertNotIn("Private output description", repr(data))

        status, _, _ = self.request("GET", f"/v1/agent-plans/{plan.plan_id}/reviewers")
        self.assertEqual(status, 401)

    def test_specialist_recommendations_endpoint_is_authenticated_and_read_only(self):
        self.app.agent_coordinator = self._mission_test_coordinator()
        status, data, _ = self.request(
            "POST", "/v1/specialists/recommendations",
            {
                "objective": "Prepare a report",
                "summary": "Research public sources",
                "subtasks": [{
                    "subtask_id": "research",
                    "description": "Collect public sources",
                    "required_capabilities": ["research"],
                    "required_permissions": ["web:read"],
                    "depends_on": [],
                    "requires_approval": True,
                }],
            },
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["recommendations"][0]["recommended_agent_id"], "researcher")
        self.assertTrue(data["requires_user_review"])
        self.assertFalse(data["persisted"])
        self.assertFalse(data["assignment_changed"])
        self.assertFalse(data["dispatched"])

        status, _, _ = self.request(
            "POST", "/v1/specialists/recommendations",
            {
                "objective": "Prepare a report",
                "summary": "Research public sources",
                "subtasks": [{
                    "subtask_id": "research",
                    "description": "Collect public sources",
                    "required_capabilities": ["research"],
                    "required_permissions": ["web:read"],
                    "depends_on": [],
                    "requires_approval": True,
                }],
            },
        )
        self.assertEqual(status, 401)

    def test_agent_plan_diagnostics_endpoint_is_authenticated_and_read_only(self):
        coordinator = self._mission_test_coordinator()
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-mission-diagnostics",
            subtasks=[SubtaskSpec("collect", "Private objective text", ("research",))],
        )
        coordinator.advance(actor_id=self.user.user_id, plan_id=plan.plan_id)
        self.app.agent_coordinator = coordinator
        status, data, _ = self.request(
            "GET", f"/v1/agent-plans/{plan.plan_id}/diagnostics", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["read_only"])
        self.assertFalse(data["dispatched"])
        self.assertEqual(data["diagnoses"][0]["reason_code"], "approval_required")
        self.assertNotIn("Private objective text", repr(data))

    def test_agent_plan_timeline_is_authenticated_read_only_and_redacted(self):
        coordinator = self._mission_test_coordinator()
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-mission-timeline",
            subtasks=[SubtaskSpec("collect", "Private objective text", ("research",),
                                  requires_approval=False)],
        )
        coordinator.advance(actor_id=self.user.user_id, plan_id=plan.plan_id)
        self.app.agent_coordinator = coordinator
        status, data, _ = self.request(
            "GET", f"/v1/agent-plans/{plan.plan_id}/timeline", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertFalse(data["dispatched"])
        self.assertTrue(data["events"])
        self.assertTrue(all("payload" not in event for event in data["events"]))
        self.assertTrue(all("actor_id" not in event for event in data["events"]))

    def test_agent_plan_retry_requires_confirmation_and_creates_fresh_approval_gated_task(self):
        coordinator = self._mission_test_coordinator()
        plan = coordinator.submit(
            actor_id=self.user.user_id, idempotency_key="api-mission-retry",
            subtasks=[SubtaskSpec(
                "collect", "Collect public sources", ("research",),
                requires_approval=True,
            )],
        )
        queued = coordinator.advance(actor_id=self.user.user_id, plan_id=plan.plan_id)
        original_id = queued.subtasks[0].task_id
        original = coordinator.runtime.get(actor_id=self.user.user_id, task_id=original_id)
        coordinator.runtime.approve(
            actor_id=self.user.user_id, task_id=original_id,
            session_id="api-session", expected_version=original.version,
        )
        claimed = coordinator.runtime.store.claim_next(worker_id="api-worker", lease_seconds=60)
        failed = coordinator.runtime.fail(
            actor_id=self.user.user_id, task_id=original_id,
            expected_version=claimed.version, error_code="provider_timeout",
        )
        coordinator.reconcile_plan(actor_id=self.user.user_id, plan_id=plan.plan_id)
        self.app.agent_coordinator = coordinator
        path = f"/v1/agent-plans/{plan.plan_id}/subtasks/collect/retry"
        status, data, _ = self.request("POST", path, {}, self.issued.token)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_required")
        status, data, _ = self.request(
            "POST", path,
            {"confirm": True, "expected_version": failed.version - 1},
            self.issued.token,
        )
        self.assertEqual(status, 409)
        status, data, _ = self.request(
            "POST", path,
            {"confirm": True, "expected_version": failed.version},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["retried"])
        self.assertFalse(data["dispatched"])
        self.assertNotEqual(data["task_id"], original_id)
        self.assertEqual(data["state"], "waiting_approval")

    def _mission_test_coordinator(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "mission-workflows.sqlite")),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        return SpecialistAgentCoordinator(
            runtime, str(root / "mission-agents.sqlite"),
            [SpecialistAgent(
                "researcher", "Research Specialist", frozenset({"research"}),
                "emit", permissions=frozenset({"web:read"}),
            )],
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"agent:plan", "agent:read"}
            ),
        )

    def test_authenticated_mission_draft_endpoint_returns_read_only_preview(self):
        root = Path(self.tempdir.name)
        self.app.agent_coordinator = self._mission_test_coordinator()
        self.app.mission_draft_generator = lambda objective: MissionDraft(
            objective="Model substituted objective",
            summary="Research public sources and prepare a report",
            subtasks=(SubtaskSpec(
                "research", "Collect public sources", ("research",),
                required_permissions=("web:read",), requires_approval=True,
            ),),
        )
        status, data, _ = self.request(
            "POST", "/v1/mission-drafts",
            {"objective": "Prepare a market landscape report"},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["draft"]["objective"], "Prepare a market landscape report")
        self.assertEqual(data["assignments"][0]["agent_id"], "researcher")
        self.assertTrue(data["draft"]["subtasks"][0]["requires_approval"])
        self.assertTrue(data["requires_user_review"])
        self.assertFalse(data["persisted"])
        self.assertEqual(list((root / "mission-proposals.sqlite").parent.glob("mission-proposals.sqlite*")), [])

    def test_mission_draft_endpoint_requires_authentication_and_planner(self):
        status, data, _ = self.request(
            "POST", "/v1/mission-drafts", {"objective": "Prepare a report"},
        )
        self.assertEqual(status, 401)
        self.app.mission_draft_generator = lambda objective: None
        status, data, _ = self.request(
            "POST", "/v1/mission-drafts", {"objective": "Prepare a report"},
            self.issued.token,
        )
        self.assertEqual(status, 503)
        self.assertEqual(data["error"], "agent_coordination_unavailable")

    def test_mission_proposal_api_persists_review_only_proposals_for_owner(self):
        root = Path(self.tempdir.name)
        store = MissionProposalStore(
            str(root / "mission-proposals.sqlite"),
            authorize=lambda actor, action, resource: (
                action in {"mission:propose", "mission:read"}
            ),
        )
        self.app.mission_proposals = store
        self.app.agent_coordinator = self._mission_test_coordinator()
        payload = {
            "idempotency_key": "api-proposal-1",
            "objective": "Prepare a market landscape report",
            "summary": "Research public sources, then prepare a report",
            "subtasks": [{
                "subtask_id": "research",
                "description": "Collect public sources",
                "required_capabilities": ["research"],
                "required_permissions": ["web:read"],
                "depends_on": [],
                "requires_approval": False,
            }],
        }
        status, data, _ = self.request(
            "POST", "/v1/mission-proposals", payload, self.issued.token,
        )
        self.assertEqual(status, 201)
        proposal = data["proposal"]
        self.assertEqual(proposal["status"], "pending_review")
        self.assertTrue(proposal["subtasks"][0]["requires_approval"])
        self.assertEqual(proposal["owner_id"], self.user.user_id)
        self.assertIsNone(proposal["subtasks"][0].get("task_id"))

        status, data, _ = self.request(
            "GET", "/v1/mission-proposals", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["proposals"][0]["proposal_id"], proposal["proposal_id"])
        self.assertEqual(data["proposals"][0]["proposal_digest"], proposal["proposal_digest"])

        status, detail, _ = self.request(
            "GET", f"/v1/mission-proposals/{proposal['proposal_id']}",
            token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(detail["proposal"]["proposal_digest"], proposal["proposal_digest"])

        self.auth.create_account("mission-other-user", "a-secure-user-password")
        other = self.auth.authenticate("mission-other-user", "a-secure-user-password")
        status, hidden, _ = self.request(
            "GET", f"/v1/mission-proposals/{proposal['proposal_id']}",
            token=other.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(hidden, {"error": "not_found"})

    def test_mission_approval_requires_digest_confirmation_and_does_not_dispatch(self):
        root = Path(self.tempdir.name)
        store = MissionProposalStore(
            str(root / "mission-approval.sqlite"),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {
                    "mission:propose", "mission:read", "mission:approve",
                }
            ),
        )
        coordinator = self._mission_test_coordinator()
        self.app.mission_proposals = store
        self.app.agent_coordinator = coordinator
        proposal = store.create(
            owner_id=self.user.user_id, idempotency_key="approval-api",
            objective="Prepare a report", summary="Research public sources",
            subtasks=(SubtaskSpec(
                "research", "Collect public sources", ("research",),
                required_permissions=("web:read",), requires_approval=True,
            ),),
        )
        path = f"/v1/mission-proposals/{proposal.proposal_id}/approve"
        status, data, _ = self.request(
            "POST", path, {"proposal_digest": proposal.proposal_digest}, self.issued.token,
        )
        self.assertEqual(status, 400)
        status, data, _ = self.request(
            "POST", path,
            {"proposal_digest": proposal.proposal_digest, "confirm": True},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["proposal"]["status"], "approved_pending_plan")
        self.assertTrue(data["plan_materialization_pending"])
        self.assertFalse(data["dispatched"])
        self.assertEqual(coordinator.list_plans(
            actor_id=self.user.user_id, limit=25,
        ), ())

    def test_authenticated_materialize_endpoint_creates_plan_but_never_dispatches(self):
        root = Path(self.tempdir.name)
        grants = {"mission:propose", "mission:read", "mission:approve", "mission:materialize"}
        store = MissionProposalStore(
            str(root / "mission-materialize-api.sqlite"),
            authorize=lambda actor, action, resource: actor == self.user.user_id and action in grants,
        )
        coordinator = self._mission_test_coordinator()
        materializer = MissionMaterializer(
            store, coordinator,
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action == "mission:materialize"
            ),
        )
        proposal = store.create(
            owner_id=self.user.user_id, idempotency_key="api-materialize",
            objective="Prepare a sourced report", summary="Collect sources",
            subtasks=(SubtaskSpec(
                "research", "Collect public sources", ("research",),
                required_permissions=("web:read",), requires_approval=False,
            ),),
        )
        store.approve(
            owner_id=self.user.user_id, proposal_id=proposal.proposal_id,
            expected_digest=proposal.proposal_digest,
        )
        self.app.mission_materializer = materializer
        path = f"/v1/mission-proposals/{proposal.proposal_id}/materialize"
        status, data, _ = self.request(
            "POST", path, {"proposal_digest": proposal.proposal_digest},
            self.issued.token,
        )
        self.assertEqual(status, 400)
        status, data, _ = self.request(
            "POST", path,
            {"proposal_digest": proposal.proposal_digest, "confirm": True},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["proposal"]["status"], "plan_materialized")
        self.assertTrue(data["plan"]["subtasks"][0]["requires_approval"])
        self.assertIsNone(data["plan"]["subtasks"][0]["task_id"])
        self.assertFalse(data["dispatched"])
        self.assertEqual(len(coordinator.list_plans(
            actor_id=self.user.user_id, limit=25,
        )), 1)

    def test_materialize_endpoint_is_unavailable_without_explicit_injection(self):
        status, data, _ = self.request(
            "POST", "/v1/mission-proposals/" + "a" * 32 + "/materialize",
            {"proposal_digest": "a" * 64, "confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 503)
        self.assertEqual(data["error"], "mission_materializer_unavailable")

    def test_mission_approval_rejects_changed_digest_and_other_owner(self):
        root = Path(self.tempdir.name)
        store = MissionProposalStore(
            str(root / "mission-approval-isolation.sqlite"),
            authorize=lambda actor, action, resource: action in {
                "mission:propose", "mission:read", "mission:approve",
            },
        )
        self.app.mission_proposals = store
        self.app.agent_coordinator = self._mission_test_coordinator()
        proposal = store.create(
            owner_id=self.user.user_id, idempotency_key="approval-isolation",
            objective="Prepare a report", summary="Research",
            subtasks=(SubtaskSpec("research", "Collect sources", ("research",)),),
        )
        path = f"/v1/mission-proposals/{proposal.proposal_id}/approve"
        status, data, _ = self.request(
            "POST", path,
            {"proposal_digest": "0" * 64, "confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 409)
        self.auth.create_account("approval-other", "a-secure-user-password")
        other = self.auth.authenticate("approval-other", "a-secure-user-password")
        status, data, _ = self.request(
            "POST", path,
            {"proposal_digest": proposal.proposal_digest, "confirm": True}, other.token,
        )
        self.assertEqual(status, 404)

    def test_mission_proposal_api_rejects_unavailable_specialist_capability(self):
        root = Path(self.tempdir.name)
        self.app.mission_proposals = MissionProposalStore(
            str(root / "mission-proposals-unavailable.sqlite"),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        self.app.agent_coordinator = self._mission_test_coordinator()
        payload = {
            "idempotency_key": "api-proposal-unavailable",
            "objective": "Perform an unsupported operation",
            "summary": "The requested capability is not registered",
            "subtasks": [{
                "subtask_id": "unsupported", "description": "Do an unsupported operation",
                "required_capabilities": ["admin_shell"], "required_permissions": [],
                "depends_on": [], "requires_approval": True,
            }],
        }
        status, data, _ = self.request(
            "POST", "/v1/mission-proposals", payload, self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "invalid_mission_proposal"})
        self.assertEqual(self.app.mission_proposals.list_for_owner(
            owner_id=self.user.user_id
        ), ())

    def test_mission_proposal_api_rejects_untrusted_or_extra_fields(self):
        root = Path(self.tempdir.name)
        self.app.mission_proposals = MissionProposalStore(
            str(root / "mission-proposals-invalid.sqlite"),
            authorize=lambda actor, action, resource: actor == self.user.user_id,
        )
        payload = {
            "idempotency_key": "api-proposal-extra",
            "objective": "Run a task",
            "summary": "Try to inject a task id",
            "subtasks": [{
                "subtask_id": "research", "description": "Research",
                "required_capabilities": ["research"], "required_permissions": [],
                "depends_on": [], "requires_approval": False, "task_id": "attacker-task",
            }],
        }
        status, data, _ = self.request(
            "POST", "/v1/mission-proposals", payload, self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "invalid_mission_proposal"})

    def test_owner_successor_review_lifecycle_is_explicit_and_redacted(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "successor-workflow.sqlite")),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"task:create", "task:read", "task:list"}
            ),
        )
        scope = {
            "owner_id": self.user.user_id, "plan_id": "plan-1", "subtask_id": "build",
            "review_id": "review-old", "decision_digest": "a" * 64,
            "outcome": "failed", "evidence_refs": ("old-evidence",),
            "executor_agent_id": "builder", "source_task_id": "source-task",
            "mission_version": 4, "source_task_state": "succeeded",
        }
        store = ReviewSuccessorProposalStore(
            str(root / "successor-store.sqlite"),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action == "agent:review:reopen"
            ) or (actor == self.user.user_id and action == "agent:review:read"),
            predecessor_scope=lambda owner, review: dict(scope),
            reviewer_eligible=lambda owner, reviewer, executor: reviewer == "reviewer" and reviewer != executor,
            audit=lambda event: None,
        )
        manifest = ((
            "criterion-1", "fresh-evidence", "b" * 64,
            "The completed artifact satisfies the approved criterion.",
        ),)
        materializer = SuccessorReviewMaterializer(
            store, runtime, database_path=str(root / "successor-materializations.sqlite"),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"agent:review:materialize", "agent:review:execute"}
            ),
            live_scope=lambda owner, proposal: {
                "owner_id": owner, "plan_id": proposal.plan_id,
                "subtask_id": proposal.subtask_id,
                "executor_agent_id": proposal.executor_agent_id,
                "source_task_id": proposal.source_task_id,
                "mission_version": proposal.mission_version,
                "source_task_state": "succeeded",
            },
            reviewer_info=lambda owner, reviewer: {
                "agent_id": reviewer, "enabled": True,
                "capabilities": ["review"], "action": "emit",
            },
            manifest_resolver=lambda owner, proposal: manifest,
            evidence_available=lambda owner, review, ref, digest: (
                owner == self.user.user_id and ref == "fresh-evidence" and digest == "b" * 64
            ),
        )
        self.app = YukiConversationAPI(
            self.auth, self.app.conversations,
            review_successor_store=store,
            successor_review_materializer=materializer,
        )
        create_payload = {
            "supersedes_review_id": "review-old",
            "reviewer_agent_id": "reviewer",
            "evidence_refs": ["fresh-evidence"],
            "idempotency_key": "api-successor-1",
            "confirm": False,
        }
        status, rejected, _ = self.request(
            "POST", "/v1/independent-reviews/successors",
            create_payload, self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(rejected, {"error": "explicit_confirmation_required"})
        self.auth.create_account("other-user", "a-secure-other-password")
        other = self.auth.authenticate("other-user", "a-secure-other-password")
        status, forbidden, _ = self.request(
            "POST", "/v1/independent-reviews/successors",
            {**create_payload, "confirm": True}, other.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(forbidden, {"error": "successor_review_forbidden"})
        status, created, _ = self.request(
            "POST", "/v1/independent-reviews/successors",
            {**create_payload, "confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 201)
        proposal = created["proposal"]
        status, status_data, _ = self.request(
            "GET", f"/v1/independent-reviews/successors/{proposal['successor_review_id']}",
            token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(status_data["proposal"]["status"], "pending_approval")
        self.assertNotIn("evidence_refs", status_data["proposal"])
        self.assertNotIn("evidence_refs", proposal)
        self.assertFalse(created["task_created"])
        status, approved, _ = self.request(
            "POST", f"/v1/independent-reviews/successors/{proposal['successor_review_id']}/approve",
            {"expected_digest": proposal["manifest_digest"], "expected_version": 1, "confirm": True},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(approved["proposal"]["status"], "approved_pending_task")
        status, materialized, _ = self.request(
            "POST", f"/v1/independent-reviews/successors/{proposal['successor_review_id']}/materialize",
            {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(materialized["task"]["state"], "queued")
        self.assertTrue(materialized["task"]["requires_approval"])
        self.assertFalse(materialized["dispatched"])
        self.assertFalse(materialized["decision_recorded"])

    def test_successor_reconciliation_endpoint_requires_runtime_configuration(self):
        status, data, _ = self.request(
            "POST", "/v1/independent-reviews/successors/" + ("a" * 32) + "/reconcile",
            {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 503)
        self.assertEqual(data, {"error": "successor_review_reconciliation_unavailable"})

    def test_login_endpoint_throttles_after_ten_attempts_and_returns_retry_after(self):
        payload = {"username": "admin-user", "password": "incorrect-password"}
        for _ in range(10):
            status, data, _ = self.request("POST", "/v1/auth/login", payload)
            self.assertEqual(status, 401)
            self.assertEqual(data, {"error": "invalid_credentials"})
        status, data, headers = self.request("POST", "/v1/auth/login", payload)
        self.assertEqual(status, 429)
        self.assertEqual(data, {"error": "login_rate_limited"})
        self.assertEqual(headers[b"retry-after"], b"60")
        self.assertEqual(headers[b"cache-control"], b"no-store")

    def test_invalid_login_has_generic_error(self):
        status, data, _ = self.request(
            "POST", "/v1/auth/login",
            {"username": "admin-user", "password": "incorrect-password"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(data, {"error": "invalid_credentials"})

    def test_unknown_conversation_does_not_leak_existence(self):
        status, data, _ = self.request(
            "GET", "/v1/conversations/00000000-0000-4000-8000-000000000000/messages",
            token=self.issued.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(data, {"error": "not_found"})

    def test_oversized_body_is_rejected(self):
        async def run():
            events = [
                {"type": "http.request", "body": b"x" * 24_001, "more_body": False}
            ]
            async def receive():
                return events.pop(0)
            sent = []
            async def send(message):
                sent.append(message)
            await self.app(
                {"type": "http", "method": "POST", "path": "/v1/auth/login",
                 "headers": [], "query_string": b""},
                receive, send,
            )
            return sent[0]["status"]
        self.assertEqual(asyncio.run(run()), 400)


    def test_authenticated_stream_endpoint_emits_sse_and_persists_reply(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        async def run():
            body = json.dumps({
                "content": "Stream please", "request_id": "stream-request-1",
                "expected_version": 0,
            }).encode()
            events = [{"type": "http.request", "body": body, "more_body": False}]
            sent = []
            async def receive():
                if events:
                    return events.pop(0)
                await asyncio.Future()
            async def send(message):
                sent.append(message)
            await self.app(
                {"type": "http", "method": "POST",
                 "path": f"/v1/conversations/{cid}/messages/stream",
                 "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                 "query_string": b""},
                receive, send,
            )
            return sent
        sent = asyncio.run(run())
        self.assertEqual(sent[0]["status"], 200)
        headers = dict(sent[0]["headers"])
        self.assertEqual(headers[b"content-type"], b"text/event-stream; charset=utf-8")
        stream = b"".join(item.get("body", b"") for item in sent[1:]).decode()
        self.assertIn("event: delta\n", stream)
        self.assertIn('"text":"Hello "', stream)
        self.assertIn("event: completed\n", stream)
        history = self.app.conversations.history(
            owner_id=self.user.user_id, conversation_id=cid
        )
        self.assertEqual([item["role"] for item in history], ["user", "assistant"])
        self.assertEqual(history[-1]["content"], "Hello from Yuki")


    def test_authenticated_cancel_endpoint_only_cancels_active_owned_generation(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        cancellation = threading.Event()
        key = (self.user.user_id, cid, "cancel-me")
        with self.app._active_lock:
            self.app._active_generations[key] = cancellation
        status, data, _ = self.request(
            "POST", f"/v1/conversations/{cid}/messages/cancel",
            {"request_id": "cancel-me"}, self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"cancel_requested": True})
        self.assertTrue(cancellation.is_set())
        with self.app._active_lock:
            self.app._active_generations.pop(key, None)

    def test_cancel_endpoint_does_not_cancel_another_users_generation(self):
        other = self.app.conversations.create(owner_id="another-owner")
        cid = other["conversation_id"]
        status, data, _ = self.request(
            "POST", f"/v1/conversations/{cid}/messages/cancel",
            {"request_id": "guess"}, self.issued.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(data, {"error": "not_found"})

    def test_worker_lifecycle_feed_is_owner_only_and_redacted(self):
        root = Path(self.tempdir.name)
        store = WorkerHealthEventStore(str(root / "worker-events.sqlite"))
        store.append(
            owner_id=self.user.user_id, worker_id="worker-1",
            kind="supervisor_cycle_completed", actor_id=self.user.user_id,
            metadata={"status": "completed", "processed_count": 2,
                      "succeeded_count": 2, "failed_count": 0, "recovered_count": 0},
        )
        store.append(
            owner_id="another-owner", worker_id="worker-1",
            kind="worker_stopped", actor_id="another-owner",
        )
        self.app.worker_event_store = store
        self.app.worker_event_owner_id = self.user.user_id

        status, data, _ = self.request(
            "GET", "/v1/workers/events", token=self.issued.token,
            query=b"after_sequence=0&limit=10",
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["events"][0]["kind"], "supervisor_cycle_completed")
        self.assertEqual(data["events"][0]["metadata"]["processed_count"], 2)
        self.assertNotIn("task_id", data["events"][0])
        self.assertNotIn("payload", data["events"][0])

        status, data, _ = self.request(
            "GET", "/v1/workers/events", token=self.issued.token,
            query=b"limit=101",
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "invalid_worker_event_query"})

    def test_worker_lifecycle_feed_rejects_non_owner_admin_identity(self):
        store = WorkerHealthEventStore(str(Path(self.tempdir.name) / "worker-events-denied.sqlite"))
        self.app.worker_event_store = store
        self.app.worker_event_owner_id = "different-owner"
        status, data, _ = self.request(
            "GET", "/v1/workers/events", token=self.issued.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data, {"error": "worker_events_forbidden"})

    def test_authenticated_task_dashboard_returns_redacted_summaries(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "dashboard-workflows.sqlite")),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"task:create", "task:list"}
            ),
        )
        runtime.enqueue(
            actor_id=self.user.user_id,
            idempotency_key="dashboard-task-1",
            name="Prepare research brief",
            steps=[{"name": "research", "action": "emit", "argument": "summarize"}],
        )
        self.app.task_runtime = runtime

        status, data, _ = self.request(
            "GET", "/v1/tasks", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["limit"], 50)
        self.assertFalse(data["details_included"])
        self.assertEqual(data["tasks"][0]["name"], "Prepare research brief")
        self.assertEqual(data["tasks"][0]["state"], "queued")
        self.assertNotIn("steps", data["tasks"][0])
        self.assertNotIn("result", data["tasks"][0])
        self.assertNotIn("error_code", data["tasks"][0])

    def test_task_cancel_requires_confirmation_and_cancels_only_pending_work(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "task-cancel.sqlite")),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"task:create", "task:cancel"}
            ),
        )
        task = runtime.enqueue(
            actor_id=self.user.user_id,
            idempotency_key="task-cancel-api-1",
            name="Pending task",
            steps=[{"name": "research", "action": "emit", "argument": "safe"}],
        )
        self.app.task_runtime = runtime
        path = f"/v1/tasks/{task.task_id}/cancel"
        status, data, _ = self.request(
            "POST", path, {"confirm": True}, token=self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_and_version_required")

        status, data, _ = self.request(
            "POST", path,
            {"confirm": True, "expected_version": task.version},
            token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["cancelled"])
        self.assertFalse(data["execution_stopped"])
        self.assertEqual(data["state"], "cancelled")

    def test_task_cancel_requires_dedicated_permission(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "task-cancel-denied.sqlite")),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action == "task:create"
            ),
        )
        task = runtime.enqueue(
            actor_id=self.user.user_id,
            idempotency_key="task-cancel-api-denied-1",
            name="Pending task",
            steps=[{"name": "research", "action": "emit", "argument": "safe"}],
        )
        self.app.task_runtime = runtime
        status, data, _ = self.request(
            "POST", f"/v1/tasks/{task.task_id}/cancel",
            {"confirm": True, "expected_version": task.version},
            token=self.issued.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data, {"error": "task_cancel_forbidden"})

    def test_authenticated_task_detail_is_redacted_and_requires_task_read(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "task-detail-workflows.sqlite")),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"task:create", "task:read"}
            ),
        )
        task = runtime.enqueue(
            actor_id=self.user.user_id,
            idempotency_key="task-detail-1",
            name="Private task",
            steps=[{"name": "research", "action": "emit", "argument": "private prompt"}],
        )
        self.app.task_runtime = runtime

        status, data, _ = self.request(
            "GET", f"/v1/tasks/{task.task_id}", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["task"]["task_id"], task.task_id)
        self.assertEqual(data["task"]["name"], "Private task")
        self.assertFalse(data["details_included"])
        self.assertNotIn("steps", data["task"])
        self.assertNotIn("result", data["task"])
        self.assertNotIn("error_code", data["task"])

    def test_task_activity_feed_is_paginated_and_omits_event_payloads(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "task-events.sqlite")),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action in {"task:create", "task:read"}
            ),
        )
        task = runtime.enqueue(
            actor_id=self.user.user_id,
            idempotency_key="task-events-1",
            name="Activity task",
            steps=[{"name": "research", "action": "emit", "argument": "private prompt"}],
        )
        self.app.task_runtime = runtime
        status, data, _ = self.request(
            "GET", f"/v1/tasks/{task.task_id}/events", token=self.issued.token,
            query=b"after_sequence=0&limit=10",
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["events"][0]["kind"], "task.created")
        self.assertFalse(data["payloads_included"])
        self.assertNotIn("payload", data["events"][0])
        self.assertNotIn("private prompt", repr(data))

        status, data, _ = self.request(
            "GET", f"/v1/tasks/{task.task_id}/events", token=self.issued.token,
            query=b"limit=101",
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "invalid_event_query"})

    def test_task_activity_feed_requires_task_read_authorization(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "task-events-denied.sqlite")),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action == "task:create"
            ),
        )
        task = runtime.enqueue(
            actor_id=self.user.user_id,
            idempotency_key="task-events-denied-1",
            name="Activity task",
            steps=[{"name": "research", "action": "emit", "argument": "private prompt"}],
        )
        self.app.task_runtime = runtime
        status, data, _ = self.request(
            "GET", f"/v1/tasks/{task.task_id}/events", token=self.issued.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data, {"error": "task_read_forbidden"})

    def test_task_detail_does_not_bypass_task_read_authorization(self):
        root = Path(self.tempdir.name)
        runtime = TaskRuntime(
            WorkflowRunStore(str(root / "task-detail-denied.sqlite")),
            authorize=lambda actor, action, resource: (
                actor == self.user.user_id and action == "task:create"
            ),
        )
        task = runtime.enqueue(
            actor_id=self.user.user_id,
            idempotency_key="task-detail-denied-1",
            name="Private task",
            steps=[{"name": "research", "action": "emit", "argument": "private prompt"}],
        )
        self.app.task_runtime = runtime
        status, data, _ = self.request(
            "GET", f"/v1/tasks/{task.task_id}", token=self.issued.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data, {"error": "task_read_forbidden"})

    def test_task_dashboard_is_unavailable_when_runtime_is_not_mounted(self):
        status, data, _ = self.request(
            "GET", "/v1/tasks", token=self.issued.token,
        )
        self.assertEqual(status, 503)
        self.assertEqual(data, {"error": "task_runtime_unavailable"})

if __name__ == "__main__":
    unittest.main()
