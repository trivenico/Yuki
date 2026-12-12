import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from api.runtime import build_conversation_runtime
from api.workflows import AuthenticatedWorkflowAPI
from api.coding_tasks import AuthenticatedCodingTaskAPI
from core.coding_tasks import CodingTaskStore
from automation.workflow_store import WorkflowRunStore
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_health import AgentHealthStore
from automation.task_runtime import TaskRuntime
from api.agents import AuthenticatedAgentRegistryAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from api.worker_fleet import AuthenticatedWorkerFleetAPI
from automation.specialist_worker_deployment import SpecialistWorkerDeployment, SpecialistWorkerFleet
from automation.worker_fleet_audit import WorkerFleetAuditStore
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.specialist_incident_scheduler import SpecialistIncidentSchedulerWorker, SpecialistIncidentSchedulerDeployment
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.approval_audit import SQLiteApprovalAuditLog
from core.approval_recovery import ApprovalRecoveryScanner
from core.pending_approvals import SQLitePendingApprovalStore
from core.structured_tool_approvals import StructuredToolApprovalService
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.task_tool_recovery import TaskToolRecoveryService
from core.task_execution_runtime import TaskExecutionRuntime
from api.task_tool_recovery import AuthenticatedTaskToolRecoveryAPI
from yuki_agent_runtime import TaskStore
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_provider_registry import OAuthProviderPresentation, PreparedOAuthProviderRegistry
from core.mcp_oauth_provider_bootstrap import PreparedOAuthProvider
from types import SimpleNamespace
from core.structured_tool_protocol import StructuredToolProtocol
from core.token_usage import TokenUsageTracker
from providers.agent_adapter import ProviderAgentAdapter


class _LifecycleEvent:
    def __init__(self):
        self.set_value = False
    def set(self):
        self.set_value = True
    def is_set(self):
        return self.set_value
    def wait(self, timeout=None):
        return self.set_value


class _LifecycleHandle:
    def __init__(self):
        self.alive = True
    def is_alive(self):
        return self.alive
    def join(self, timeout):
        self.alive = False


class _LifecycleAdapter:
    def __init__(self):
        self.started = []
    def create_stop_event(self):
        return _LifecycleEvent()
    def create_ready_event(self):
        return _LifecycleEvent()
    def start(self, target, *, stop_event, ready_event, worker_id):
        self.started.append(worker_id)
        ready_event.set()
        return _LifecycleHandle()


class _NoApprovals:
    def authorize_tool(self, name):
        return False


def _loop():
    def model(**kwargs):
        return {"text": "Runtime ready", "tool_calls": {"tool_calls": []}}
    protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
    return AgentExecutionLoop(model, protocol)


class ConversationRuntimeTests(unittest.TestCase):
    def test_runtime_injects_cached_owner_scoped_usage_tracker(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            tracker = TokenUsageTracker(session_id="opaque-owner-scope")
            class Provider:
                model = "unit-model"
                def generate_chat(self, *, messages, tools, tool_choice):
                    return {
                        "text": "ok", "tool_calls": {"tool_calls": []},
                        "usage": {"input_tokens": 13, "output_tokens": 5},
                    }
            owner_loop = AgentExecutionLoop(
                ProviderAgentAdapter(Provider()),
                StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals())),
            )
            factory_calls = []
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_loop_for_owner=lambda owner_id: owner_loop,
                token_usage_tracker_for_owner=lambda owner_id: (
                    factory_calls.append(owner_id) or tracker
                ),
            )
            try:
                first = runtime.application.conversations.agent_loop_for_owner("owner-a")
                second = runtime.application.conversations.agent_loop_for_owner("owner-a")
                self.assertIs(first, second)
                self.assertIs(first.model.usage_tracker, tracker)
                first.model(
                    messages=[{"role": "user", "content": "hello"}], tools=[],
                )
                self.assertEqual(tracker.summary()["total_tokens"], 18)
                self.assertEqual(factory_calls, ["owner-a"])
            finally:
                runtime.close()

    def test_runtime_rejects_shared_persistent_usage_path(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            class Provider:
                def generate_chat(self, *, messages, tools, tool_choice):
                    return {"text": "ok", "tool_calls": {"tool_calls": []}}
            loops = {
                owner: AgentExecutionLoop(
                    ProviderAgentAdapter(Provider()),
                    StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals())),
                ) for owner in ("owner-a", "owner-b")
            }
            def tracker_factory(owner_id):
                return TokenUsageTracker(
                    Path(directory) / "shared-usage.json",
                    session_id=f"opaque-{owner_id}",
                )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_loop_for_owner=lambda owner_id: loops[owner_id],
                token_usage_tracker_for_owner=tracker_factory,
            )
            try:
                runtime.application.conversations.agent_loop_for_owner("owner-a")
                with self.assertRaisesRegex(ValueError, "paths must be unique"):
                    runtime.application.conversations.agent_loop_for_owner("owner-b")
            finally:
                runtime.close()

    def test_runtime_requires_owner_loop_resolver_for_owner_usage(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(ValueError, "requires agent_loop_for_owner"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    token_usage_tracker_for_owner=lambda owner_id: TokenUsageTracker(),
                )

    def test_runtime_rejects_shared_usage_tracker_across_owner_loops(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            tracker = TokenUsageTracker(session_id="opaque-owner-scope")
            class Provider:
                def generate_chat(self, *, messages, tools, tool_choice):
                    return {"text": "ok", "tool_calls": {"tool_calls": []}}
            loops = {
                owner: AgentExecutionLoop(
                    ProviderAgentAdapter(Provider()),
                    StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals())),
                ) for owner in ("owner-a", "owner-b")
            }
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_loop_for_owner=lambda owner_id: loops[owner_id],
                token_usage_tracker_for_owner=lambda owner_id: tracker,
            )
            try:
                runtime.application.conversations.agent_loop_for_owner("owner-a")
                with self.assertRaisesRegex(ValueError, "must not be shared across owners"):
                    runtime.application.conversations.agent_loop_for_owner("owner-b")
            finally:
                runtime.close()

    def test_runtime_rejects_unrelated_stream_adapter_with_usage_tracking(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            class Provider:
                def generate_chat(self, *, messages, tools, tool_choice):
                    return {"text": "ok", "tool_calls": {"tool_calls": []}}
            loop = AgentExecutionLoop(
                ProviderAgentAdapter(Provider()),
                StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals())),
                stream_model=lambda **kwargs: iter(()),
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_loop_for_owner=lambda owner_id: loop,
                token_usage_tracker_for_owner=lambda owner_id: TokenUsageTracker(
                    session_id="opaque-owner-scope"
                ),
            )
            try:
                with self.assertRaisesRegex(TypeError, "streaming path"):
                    runtime.application.conversations.agent_loop_for_owner("owner-a")
            finally:
                runtime.close()

    def test_runtime_rejects_shared_owner_loop_usage_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            tracker = TokenUsageTracker(session_id="opaque-owner-scope")
            class Provider:
                def generate_chat(self, *, messages, tools, tool_choice):
                    return {"text": "ok", "tool_calls": {"tool_calls": []}}
            shared_loop = AgentExecutionLoop(
                ProviderAgentAdapter(Provider()),
                StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals())),
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_loop_for_owner=lambda owner_id: shared_loop,
                token_usage_tracker_for_owner=lambda owner_id: tracker,
            )
            try:
                runtime.application.conversations.agent_loop_for_owner("owner-a")
                with self.assertRaisesRegex(ValueError, "must not be shared"):
                    runtime.application.conversations.agent_loop_for_owner("owner-b")
            finally:
                runtime.close()


    def test_runtime_wires_shared_ledger_into_primary_and_owner_approval_loops(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            ledger = SQLiteToolExecutionLedger(str(root / "tool-executions.sqlite"))
            primary = _loop()
            audit = SQLiteApprovalAuditLog(str(root / "approval-audit.sqlite"))
            audit.append(event_type="execution_started", pending_id="runtime-pending",
                         actor="owner", skill_id="email.send")
            scanner = ApprovalRecoveryScanner(audit)
            primary.approval_service = StructuredToolApprovalService(
                pending_store=SQLitePendingApprovalStore(str(root / "primary-pending.sqlite")),
                tool_protocol=primary.tool_protocol, audit_log=audit,
            )
            owner_loop = _loop()
            owner_loop.approval_service = StructuredToolApprovalService(
                pending_store=SQLitePendingApprovalStore(str(root / "owner-pending.sqlite")),
                tool_protocol=owner_loop.tool_protocol, audit_log=audit,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=primary,
                agent_loop_for_owner=lambda owner_id: owner_loop,
                approval_recovery_scanner=scanner,
                tool_execution_ledger=ledger,
            )
            self.assertIs(primary.approval_service.execution_ledger, ledger)
            self.assertIs(primary.approval_service.audit_log, scanner.audit_log)
            resolved = runtime.application.conversations.agent_loop_for_owner("owner-1")
            self.assertIs(resolved.approval_service.execution_ledger, ledger)
            self.assertIs(resolved.approval_service.audit_log, scanner.audit_log)
            # A legacy audit event without execution/call correlation cannot be
            # safely matched to a ledger record; absence is not proof of no execution.
            self.assertEqual(scanner.scan()[0].ledger_status, "identity_unbound")
            runtime.close()

    def test_runtime_creates_ledger_from_configured_private_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            primary = _loop()
            primary.approval_service = StructuredToolApprovalService(
                pending_store=SQLitePendingApprovalStore(str(root / "pending.sqlite")),
                tool_protocol=primary.tool_protocol,
                audit_log=SQLiteApprovalAuditLog(str(root / "audit.sqlite")),
            )
            runtime = build_conversation_runtime(
                {
                    "storage_backend": "sqlite", "workspace": directory,
                    "tool_execution_ledger_path": str(root / "tool-executions.sqlite"),
                },
                auth_service=auth, agent_loop=primary,
            )
            self.assertIsInstance(primary.approval_service.execution_ledger, SQLiteToolExecutionLedger)
            self.assertTrue((root / "tool-executions.sqlite").exists())
            scanner = runtime.application.approval_recovery_scanner
            self.assertIsInstance(scanner, ApprovalRecoveryScanner)
            self.assertIs(scanner.audit_log, primary.approval_service.audit_log)
            self.assertIs(scanner.execution_ledger, primary.approval_service.execution_ledger)
            runtime.close()

    def test_runtime_rejects_recovery_scanner_with_different_audit_log(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            primary = _loop()
            service = StructuredToolApprovalService(
                pending_store=SQLitePendingApprovalStore(str(root / "pending.sqlite")),
                tool_protocol=primary.tool_protocol,
                audit_log=SQLiteApprovalAuditLog(str(root / "approval-audit.sqlite")),
            )
            primary.approval_service = service
            scanner = ApprovalRecoveryScanner(
                SQLiteApprovalAuditLog(str(root / "different-approval-audit.sqlite"))
            )
            ledger = SQLiteToolExecutionLedger(str(root / "tool-executions.sqlite"))
            with self.assertRaisesRegex(ValueError, "must share the same audit log"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=primary,
                    approval_recovery_scanner=scanner,
                    tool_execution_ledger=ledger,
                )

    def test_runtime_rejects_approval_loop_without_execution_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            primary = _loop()
            primary.approval_service = StructuredToolApprovalService(
                pending_store=SQLitePendingApprovalStore(str(root / "pending.sqlite")),
                tool_protocol=primary.tool_protocol,
                audit_log=SQLiteApprovalAuditLog(str(root / "audit.sqlite")),
            )
            with self.assertRaisesRegex(ValueError, "require tool_execution_ledger"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=primary,
                )


    def test_runtime_rejects_owner_approval_loop_without_shared_recovery_scanner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            ledger = SQLiteToolExecutionLedger(str(root / "tool-executions.sqlite"))
            owner_loop = _loop()
            owner_loop.approval_service = StructuredToolApprovalService(
                pending_store=SQLitePendingApprovalStore(str(root / "owner-pending.sqlite")),
                tool_protocol=owner_loop.tool_protocol,
                audit_log=SQLiteApprovalAuditLog(str(root / "owner-audit.sqlite")),
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_loop_for_owner=lambda owner_id: owner_loop,
                tool_execution_ledger=ledger,
            )
            with self.assertRaisesRegex(ValueError, "shared approval recovery scanner"):
                runtime.application.conversations.agent_loop_for_owner("owner-1")
            runtime.close()

    def test_runtime_rejects_invalid_execution_ledger_before_opening_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "tool_execution_ledger"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), tool_execution_ledger=object(),
                )

    def test_runtime_mounts_authenticated_task_tool_recovery_api_when_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            tasks = TaskStore(root / "tasks.sqlite")
            ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite"))
            audit = SQLiteTaskToolAuditLog(str(root / "task-audit.sqlite"))
            recovery = TaskToolRecoveryService(
                task_store=tasks, execution_ledger=ledger, audit_log=audit,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                task_tool_recovery_service=recovery,
            )
            self.assertIsInstance(runtime.app, AuthenticatedTaskToolRecoveryAPI)
            self.assertIs(runtime.app.recovery, recovery)
            runtime.close()

    def test_task_execution_runtime_shares_ledger_and_mounts_its_recovery_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            tasks = TaskStore(root / "tasks.sqlite")
            ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite"))
            audit = SQLiteTaskToolAuditLog(str(root / "task-audit.sqlite"))
            loop = _loop()
            task_runtime = TaskExecutionRuntime(
                task_store=tasks, execution_ledger=ledger, audit_log=audit,
                tool_protocol=loop.tool_protocol, agent_loop=loop,
                tool_definitions=[], worker_id="runtime-worker",
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                task_execution_runtime=task_runtime,
                task_plan_recovery_authorize=lambda **_: True,
                task_plan_recovery_verify_outcome=lambda **_: {
                    "verified": True, "resolution": "confirmed_not_executed",
                },
            )
            self.assertIs(runtime.task_plan_recovery_service._store, tasks)
            self.assertIs(runtime.task_plan_recovery_service._store, task_runtime.task_store)
            self.assertIs(runtime.app.recovery, task_runtime.recovery)
            self.assertIs(runtime.app.recovery._ledger, ledger)
            self.assertIs(runtime.application.conversations.tool_execution_ledger, ledger)
            self.assertIs(runtime.task_execution_runtime, task_runtime)
            runtime.close()

    def test_runtime_rejects_task_runtime_with_a_different_conversation_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            tasks = TaskStore(root / "tasks.sqlite")
            task_ledger = SQLiteToolExecutionLedger(str(root / "task-ledger.sqlite"))
            conversation_ledger = SQLiteToolExecutionLedger(str(root / "conversation-ledger.sqlite"))
            audit = SQLiteTaskToolAuditLog(str(root / "task-audit.sqlite"))
            loop = _loop()
            task_runtime = TaskExecutionRuntime(
                task_store=tasks, execution_ledger=task_ledger, audit_log=audit,
                tool_protocol=loop.tool_protocol, agent_loop=loop,
                tool_definitions=[], worker_id="runtime-worker",
            )
            with self.assertRaisesRegex(ValueError, "must share one execution ledger"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    tool_execution_ledger=conversation_ledger,
                    task_execution_runtime=task_runtime,
                )

    def test_runtime_mounts_authenticated_workflow_api_when_store_is_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            workflows = WorkflowRunStore(str(root / "workflows.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), workflow_runs=workflows,
            )
            self.assertIsInstance(runtime.app, AuthenticatedWorkflowAPI)
            self.assertIs(runtime.app.store, workflows)
            runtime.close()

    def test_runtime_mounts_authenticated_coding_task_api_when_store_is_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            tasks = CodingTaskStore(str(root / "coding-tasks.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), coding_task_store=tasks,
            )
            self.assertIsInstance(runtime.app, AuthenticatedCodingTaskAPI)
            self.assertIs(runtime.app.store, tasks)
            runtime.close()

    def test_runtime_mounts_authenticated_agent_registry_when_coordinator_is_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            workflows = WorkflowRunStore(str(root / "agent-workflows.sqlite"))
            task_runtime = TaskRuntime(workflows, authorize=lambda *_: True)
            coordinator = SpecialistAgentCoordinator(
                task_runtime, str(root / "agents.sqlite"),
                [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
                authorize=lambda *_: True,
            )
            health = AgentHealthStore(str(root / "agent-health.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), agent_coordinator=coordinator,
                agent_health_store=health,
            )
            self.assertIsInstance(runtime.app, AuthenticatedAgentRegistryAPI)
            self.assertIs(runtime.app.coordinator, coordinator)
            self.assertIs(runtime.app.health_store, health)
            runtime.close()

    def test_runtime_mounts_worker_fleet_api_only_with_matching_audit_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            deployment = SpecialistWorkerDeployment(
                worker=SimpleNamespace(worker_id="worker-a"),
                supervisor=object(), process_manager=object(),
            )
            fleet = SpecialistWorkerFleet((deployment,))
            audit = WorkerFleetAuditStore(str(root / "worker-audit.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                worker_fleet=fleet, worker_fleet_audit_store=audit,
            )
            self.assertIsInstance(runtime.app, AuthenticatedWorkerFleetAPI)
            self.assertIs(runtime.app.fleet, fleet)
            self.assertIs(runtime.app.audit_store, audit)
            runtime.close()

    def test_runtime_rejects_worker_fleet_without_audit_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            deployment = SpecialistWorkerDeployment(
                worker=SimpleNamespace(worker_id="worker-a"),
                supervisor=object(), process_manager=object(),
            )
            fleet = SpecialistWorkerFleet((deployment,))
            with self.assertRaisesRegex(ValueError, "worker_fleet and worker_fleet_audit_store"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), worker_fleet=fleet,
                )

    def test_runtime_uses_configured_store_and_closes_idempotently(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
            )
            self.assertIsInstance(runtime.store, ConversationStore)
            conversation = runtime.app.conversations.create(owner_id="runtime-user")
            self.assertEqual(conversation["owner_id"], "runtime-user")
            runtime.close()
            runtime.close()
            self.assertTrue(runtime._closed)

    def test_concurrent_runtime_close_serializes_resource_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
            )
            entered = threading.Event()
            release = threading.Event()
            close_calls = []
            original_close = runtime.application.close

            def blocked_close():
                close_calls.append(1)
                entered.set()
                if not release.wait(2):
                    raise RuntimeError("test_shutdown_release_timeout")
                original_close()

            runtime.application.close = blocked_close
            errors = []

            def close_runtime():
                try:
                    runtime.close()
                except Exception as exc:
                    errors.append(exc)

            first = threading.Thread(target=close_runtime)
            second = threading.Thread(target=close_runtime)
            first.start()
            self.assertTrue(entered.wait(2))
            second.start()
            time.sleep(0.05)
            release.set()
            first.join(2)
            second.join(2)
            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(close_calls, [1])
            self.assertTrue(runtime._closed)

    def test_runtime_owns_and_closes_injected_owner_memory_provider(self):
        class Provider:
            def __init__(self):
                self.calls = []
                self.close_count = 0
            def __call__(self, owner_id):
                self.calls.append(owner_id)
                raise AssertionError("provider should be lazy until a chat turn")
            def close(self):
                self.close_count += 1

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            memory_provider = Provider()
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                memory_for_owner=memory_provider,
            )
            self.assertIs(runtime.application.memory_provider, memory_provider)
            self.assertEqual(memory_provider.calls, [])
            runtime.close()
            runtime.close()
            self.assertEqual(memory_provider.close_count, 1)

    def test_runtime_builds_owner_memory_factory_with_explicit_embedding_provider(self):
        class Embedder:
            def generate_embeddings(self, *, inputs):
                return [[1.0, 0.0] for _ in inputs]

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            runtime = build_conversation_runtime(
                {
                    "storage_backend": "sqlite",
                    "workspace": directory,
                    "memory_enabled": True,
                    "memory_semantic_retrieval": True,
                    "memory_directory": str(Path(directory) / "memory"),
                },
                auth_service=auth,
                agent_loop=_loop(),
                memory_embedding_provider=Embedder(),
            )
            factory = runtime.application.memory_provider
            self.assertIsNotNone(factory)
            first = factory("owner-a")
            second = factory("owner-b")
            self.assertIsNot(first, second)
            self.assertFalse(first.enabled)
            self.assertFalse(first.context_enabled)
            runtime.close()
            with self.assertRaisesRegex(RuntimeError, "closed"):
                factory("owner-a")

    def test_runtime_wires_authenticated_owner_execution_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            calls = []
            owner_loop = _loop()
            factory = lambda owner_id: calls.append(owner_id) or owner_loop
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), agent_loop_for_owner=factory,
            )
            resolver = runtime.app.conversations.agent_loop_for_owner
            self.assertIsNot(resolver, factory)
            self.assertIs(resolver("owner-a"), owner_loop)
            self.assertEqual(calls, ["owner-a"])
            runtime.close()

    def test_runtime_rejects_invalid_owner_execution_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "agent_loop_for_owner"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), agent_loop_for_owner=object(),
                )

    def test_runtime_injects_provider_catalog_callback(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            catalog = lambda: [{"name": "ollama", "ready": True}]
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), provider_catalog=catalog,
            )
            self.assertIs(runtime.app.provider_catalog, catalog)
            self.assertEqual(runtime.app.provider_catalog()[0]["name"], "ollama")
            runtime.close()

    def test_runtime_injects_provider_selection_callback(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            selector = lambda name: {"name": name}
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), provider_selector=selector,
            )
            self.assertIs(runtime.app.provider_selector, selector)
            runtime.close()

    def test_runtime_mounts_oauth_apis_with_trusted_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            registry = SQLiteOAuthConnectionRegistry(str(root / "oauth.sqlite"))
            authorization_resolver = lambda provider: None
            disconnect_resolver = lambda provider: None
            catalog = lambda: [{"provider_id": "example", "available": False}]
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                oauth_connections=registry,
                oauth_disconnect_service_for_provider=disconnect_resolver,
                oauth_authorization_service_for_provider=authorization_resolver,
                oauth_provider_catalog=catalog,
            )
            self.assertIsInstance(runtime.app, AuthenticatedOAuthAuthorizationAPI)
            self.assertIsInstance(runtime.app.app, AuthenticatedOAuthConnectionAPI)
            self.assertIs(runtime.app._provider_catalog, catalog)
            runtime.close()

    def test_runtime_wires_prepared_registry_resolver_and_safe_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            registry = SQLiteOAuthConnectionRegistry(str(root / "oauth.sqlite"))
            service = SimpleNamespace(begin=lambda **kwargs: {}, complete=lambda **kwargs: {})
            prepared = PreparedOAuthProvider(
                provider_id="example", issuer="https://issuer.example",
                resource="https://mcp.example", client_id="private-client",
                registration_method="pre_registered",
                redirect_uri="https://app.example/oauth/callback/example",
                scopes=("read",), authorization_service=service,
            )
            providers = PreparedOAuthProviderRegistry(
                {"example": prepared},
                {"example": OAuthProviderPresentation("Example", "Trusted integration")},
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                oauth_connections=registry,
                oauth_disconnect_service_for_provider=lambda provider: None,
                prepared_oauth_provider_registry=providers,
            )
            self.assertIs(runtime.app._service_for_provider("example"), service)
            self.assertEqual(runtime.app._provider_catalog(), ({
                "provider_id": "example", "display_name": "Example",
                "description": "Trusted integration", "available": True,
            },))
            self.assertIsNone(runtime.app._service_for_provider("unknown"))
            runtime.close()

    def test_runtime_rejects_registry_combined_with_explicit_oauth_resolver(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            connection_registry = SQLiteOAuthConnectionRegistry(str(root / "oauth.sqlite"))
            service = SimpleNamespace(begin=lambda **kwargs: {}, complete=lambda **kwargs: {})
            prepared = PreparedOAuthProvider(
                provider_id="example", issuer="https://issuer.example",
                resource="https://mcp.example", client_id="private-client",
                registration_method="pre_registered",
                redirect_uri="https://app.example/oauth/callback/example",
                scopes=("read",), authorization_service=service,
            )
            providers = PreparedOAuthProviderRegistry(
                {"example": prepared}, {"example": OAuthProviderPresentation("Example")}
            )
            with self.assertRaisesRegex(ValueError, "cannot be combined"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    oauth_connections=connection_registry,
                    oauth_disconnect_service_for_provider=lambda provider: None,
                    oauth_authorization_service_for_provider=lambda provider: service,
                    prepared_oauth_provider_registry=providers,
                )

    def test_runtime_rejects_oauth_catalog_without_authorization_resolver(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(ValueError, "requires authorization service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    oauth_provider_catalog=lambda: [],
                )

    def test_asgi_lifespan_starts_and_stops_injected_incident_scheduler(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            audit = SpecialistToolAuditStore(str(root / "audit.sqlite"))
            worker = SpecialistIncidentSchedulerWorker(audit, worker_id="incident-scan")
            adapter = _LifecycleAdapter()
            deployment = SpecialistIncidentSchedulerDeployment(worker, adapter)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                specialist_tool_audit_store=audit,
                incident_scheduler_deployment=deployment,
            )
            self.assertEqual(adapter.started, [])
            events = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
            sent = []
            async def receive():
                return events.pop(0)
            async def send(message):
                sent.append(message)
            import asyncio
            asyncio.run(runtime({"type": "lifespan"}, receive, send))
            self.assertEqual(adapter.started, ["incident-scan"])
            self.assertEqual(sent, [
                {"type": "lifespan.startup.complete"},
                {"type": "lifespan.shutdown.complete"},
            ])
            self.assertEqual(deployment.health()["status"], "stopped")
            self.assertEqual(runtime.health["incident_scheduler"]["status"], "stopped")
            self.assertIsNone(runtime.health["shutdown_error"])

    def test_incident_scheduler_shutdown_timeout_remains_retryable(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000,
            )
            audit = SpecialistToolAuditStore(str(Path(directory) / "audit.sqlite"))
            worker = SpecialistIncidentSchedulerWorker(audit, worker_id="stuck-incident-scan")

            class _StuckHandle:
                def __init__(self):
                    self.alive = True
                def is_alive(self):
                    return self.alive
                def join(self, timeout):
                    pass

            class _StuckAdapter(_LifecycleAdapter):
                def start(self, target, *, stop_event, ready_event, worker_id):
                    self.started.append(worker_id)
                    ready_event.set()
                    self.handle = _StuckHandle()
                    return self.handle

            adapter = _StuckAdapter()
            deployment = SpecialistIncidentSchedulerDeployment(worker, adapter)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
                specialist_tool_audit_store=audit,
                incident_scheduler_deployment=deployment,
            )
            deployment.start()
            runtime.close()
            self.assertFalse(runtime._closed)
            self.assertEqual(
                runtime.health["shutdown_error"],
                "incident_scheduler_shutdown_timeout",
            )
            adapter.handle.alive = False
            runtime.close()
            self.assertTrue(runtime._closed)
            self.assertIsNone(runtime.health["shutdown_error"])

    def test_runtime_rejects_incident_scheduler_without_matching_audit_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            audit = SpecialistToolAuditStore(str(Path(directory) / "audit.sqlite"))
            worker = SpecialistIncidentSchedulerWorker(audit, worker_id="incident-scan")
            deployment = SpecialistIncidentSchedulerDeployment(worker, _LifecycleAdapter())
            with self.assertRaisesRegex(ValueError, "requires specialist_tool_audit_store"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    incident_scheduler_deployment=deployment,
                )

    def test_asgi_startup_scans_approval_recovery_and_reports_safe_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            audit = SQLiteApprovalAuditLog(str(root / "approval-audit.sqlite"))
            audit.append(event_type="execution_started", pending_id="pending-secret",
                         actor="owner-secret", skill_id="email.send")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                approval_recovery_scanner=ApprovalRecoveryScanner(audit),
            )
            events = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
            sent = []
            async def receive():
                return events.pop(0)
            async def send(message):
                sent.append(message)
            import asyncio
            asyncio.run(runtime({"type": "lifespan"}, receive, send))
            self.assertEqual(sent, [
                {"type": "lifespan.startup.complete"},
                {"type": "lifespan.shutdown.complete"},
            ])
            self.assertEqual(runtime.health["approval_recovery"], {
                "status": "review_required", "candidate_count": 1,
            })
            self.assertEqual(runtime.health["status"], "degraded")
            self.assertNotIn("pending-secret", str(runtime.health))
            self.assertNotIn("owner-secret", str(runtime.health))

    def test_asgi_startup_fails_closed_on_corrupt_approval_audit(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            audit_path = str(root / "approval-audit.sqlite")
            audit = SQLiteApprovalAuditLog(audit_path)
            audit.append(event_type="execution_started", pending_id="pending-1",
                         actor="owner", skill_id="email.send")
            with sqlite3.connect(audit_path) as db:
                db.execute("UPDATE approval_audit_events SET skill_id = 'tampered'")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                approval_recovery_scanner=ApprovalRecoveryScanner(audit),
            )
            events = [{"type": "lifespan.startup"}]
            sent = []
            async def receive():
                return events.pop(0)
            async def send(message):
                sent.append(message)
            import asyncio
            asyncio.run(runtime({"type": "lifespan"}, receive, send))
            self.assertEqual(sent, [{
                "type": "lifespan.startup.failed", "message": "runtime_startup_failed",
            }])
            self.assertTrue(runtime._closed)

    def test_asgi_startup_cleanup_failure_is_visible_and_retryable(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
            )
            original_close = runtime.application.close
            with patch.object(runtime.application, "refresh_approval_recovery", side_effect=RuntimeError("startup failed")), patch.object(
                runtime.application, "close", side_effect=[OSError("temporary close failure"), original_close],
            ):
                events = [{"type": "lifespan.startup"}]
                sent = []
                async def receive():
                    return events.pop(0)
                async def send(message):
                    sent.append(message)
                import asyncio
                asyncio.run(runtime({"type": "lifespan"}, receive, send))
                self.assertEqual(sent, [{"type": "lifespan.startup.failed", "message": "runtime_startup_failed"}])
                self.assertFalse(runtime._closed)
                self.assertEqual(runtime.health["status"], "degraded")
                self.assertEqual(runtime.health["startup_cleanup_error"], "OSError")
                runtime.close()
                self.assertTrue(runtime._closed)
                self.assertIsNone(runtime.health["startup_cleanup_error"])

    def test_asgi_lifespan_closes_storage_on_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
            )
            events = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
            sent = []
            async def receive():
                return events.pop(0)
            async def send(message):
                sent.append(message)
            import asyncio
            asyncio.run(runtime({"type": "lifespan"}, receive, send))
            self.assertEqual(sent, [
                {"type": "lifespan.startup.complete"},
                {"type": "lifespan.shutdown.complete"},
            ])
            self.assertTrue(runtime._closed)

    def test_runtime_drains_admitted_http_requests_before_closing_dependencies(self):
        import asyncio
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory,
                 "api_request_drain_timeout_seconds": 2.0},
                auth_service=auth, agent_loop=_loop(),
            )
            entered = asyncio.Event()
            release = asyncio.Event()

            async def blocking_web(scope, receive, send):
                entered.set()
                await release.wait()
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b"ok"})

            runtime.web = blocking_web

            async def exercise():
                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}
                async def send(message):
                    return None

                request = asyncio.create_task(runtime(
                    {"type": "http", "method": "GET", "path": "/health",
                     "headers": [], "query_string": b"", "http_version": "1.1"},
                    receive, send,
                ))
                await asyncio.wait_for(entered.wait(), timeout=1.0)
                self.assertEqual(runtime.health["active_http_requests"], 1)
                shutdown = asyncio.create_task(asyncio.to_thread(runtime.close))
                await asyncio.sleep(0.02)
                self.assertFalse(shutdown.done())
                self.assertFalse(runtime._application_closed)
                release.set()
                await request
                await shutdown
                self.assertEqual(runtime.health["active_http_requests"], 0)
                self.assertTrue(runtime._closed)

            asyncio.run(exercise())

    def test_request_drain_timeout_keeps_dependencies_open_and_can_retry(self):
        import asyncio
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory,
                 "api_request_drain_timeout_seconds": 0.01},
                auth_service=auth, agent_loop=_loop(),
            )
            entered = asyncio.Event()
            release = asyncio.Event()

            async def blocking_web(scope, receive, send):
                entered.set()
                await release.wait()

            runtime.web = blocking_web

            async def exercise():
                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}
                async def send(message):
                    return None

                request = asyncio.create_task(runtime(
                    {"type": "http", "method": "GET", "path": "/health",
                     "headers": [], "query_string": b"", "http_version": "1.1"},
                    receive, send,
                ))
                await asyncio.wait_for(entered.wait(), timeout=1.0)
                with self.assertRaisesRegex(RuntimeError, "timed out draining"):
                    await asyncio.to_thread(runtime.close)
                self.assertEqual(runtime.health["request_drain_error"], "http_request_drain_timeout")
                self.assertFalse(runtime._application_closed)
                release.set()
                await request
                await asyncio.to_thread(runtime.close)
                self.assertTrue(runtime._closed)

            asyncio.run(exercise())

    def test_runtime_rejects_http_requests_after_shutdown_begins(self):
        import asyncio
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
            )
            runtime.close()
            sent = []

            async def receive():
                raise AssertionError("unavailable runtime must not read request bodies")

            async def send(message):
                sent.append(message)

            asyncio.run(runtime(
                {"type": "http", "method": "GET", "path": "/v1/health",
                 "headers": [], "query_string": b"", "http_version": "1.1"},
                receive, send,
            ))
            self.assertEqual(sent[0]["status"], 503)
            self.assertIn(b"runtime_unavailable", sent[1]["body"])
            self.assertEqual(sent[0]["headers"][-1], (b"cache-control", b"no-store"))

    def test_runtime_rejects_lifespan_restart_after_terminal_shutdown(self):
        import asyncio
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
            )
            runtime.close()
            sent = []

            async def receive():
                return {"type": "lifespan.startup"}

            async def send(message):
                sent.append(message)

            asyncio.run(runtime({"type": "lifespan"}, receive, send))
            self.assertEqual(sent, [{
                "type": "lifespan.startup.failed",
                "message": "runtime_unavailable",
            }])
            self.assertTrue(runtime._closed)

    def test_runtime_mounts_recovery_from_shared_task_execution_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            task_store = TaskStore(root / "tasks.sqlite")
            ledger = SQLiteToolExecutionLedger(str(root / "task-ledger.sqlite"))
            audit = SQLiteTaskToolAuditLog(str(root / "task-audit.sqlite"))
            loop = _loop()
            task_runtime = TaskExecutionRuntime(
                task_store=task_store,
                execution_ledger=ledger,
                audit_log=audit,
                tool_protocol=loop.tool_protocol,
                agent_loop=loop,
                tool_definitions=[],
                worker_id="api-task-worker",
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
                task_execution_runtime=task_runtime,
            )
            self.assertIsInstance(runtime.app, AuthenticatedTaskToolRecoveryAPI)
            self.assertIs(runtime.app.recovery, task_runtime.recovery)
            self.assertEqual(runtime.health["task_execution"]["status"], "ready")
            self.assertEqual(runtime.health["task_execution"]["worker_mode"], "host_supervised_run_once")
            runtime.close()
            self.assertEqual(task_runtime.health["status"], "closed")
            self.assertTrue(runtime._application_closed)
            self.assertTrue(runtime.application.closed)

    def test_task_execution_runtime_has_one_api_host_and_owner_only_close(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite"), password_iterations=100_000,
            )
            loop = _loop()
            task_runtime = TaskExecutionRuntime(
                task_store=TaskStore(root / "tasks.sqlite"),
                execution_ledger=SQLiteToolExecutionLedger(str(root / "ledger.sqlite")),
                audit_log=SQLiteTaskToolAuditLog(str(root / "audit.sqlite")),
                tool_protocol=loop.tool_protocol,
                agent_loop=loop,
                tool_definitions=[],
                worker_id="exclusive-api-host-worker",
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                task_execution_runtime=task_runtime,
            )
            with self.assertRaisesRegex(
                RuntimeError, "close_requires_host_owner",
            ):
                task_runtime.close()
            with self.assertRaisesRegex(
                ValueError, "already_has_api_host",
            ):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    task_execution_runtime=task_runtime,
                )
            self.assertEqual(task_runtime.health["status"], "ready")
            runtime.close()
            self.assertEqual(task_runtime.health["status"], "closed")

    def test_runtime_rejects_two_task_recovery_composition_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            task_store = TaskStore(root / "tasks.sqlite")
            ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite"))
            audit = SQLiteTaskToolAuditLog(str(root / "audit.sqlite"))
            recovery = TaskToolRecoveryService(
                task_store=task_store, execution_ledger=ledger, audit_log=audit,
            )
            loop = _loop()
            task_runtime = TaskExecutionRuntime(
                task_store=task_store, execution_ledger=ledger, audit_log=audit,
                tool_protocol=loop.tool_protocol, agent_loop=loop,
                tool_definitions=[], worker_id="api-task-worker",
            )
            with self.assertRaisesRegex(ValueError, "not both"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    task_tool_recovery_service=recovery,
                    task_execution_runtime=task_runtime,
                )

    def test_api_composition_retains_application_when_cleanup_fails(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000,
            )
            with patch(
                "api.runtime.build_conversation_application_runtime",
            ) as build_application:
                application = build_application.return_value
                application.conversations = object()
                application.store = object()
                application.close.side_effect = OSError("secondary close failure")
                with patch(
                    "api.runtime.YukiConversationAPI",
                    side_effect=RuntimeError("original API composition failure"),
                ):
                    with self.assertRaisesRegex(
                        RuntimeError, "original API composition failure",
                    ) as raised:
                        build_conversation_runtime(
                            {"storage_backend": "sqlite", "workspace": directory},
                            auth_service=auth, agent_loop=_loop(),
                        )
                application.close.assert_called_once_with()
                self.assertEqual(raised.exception.yuki_cleanup_failures, (application,))

    def test_invalid_dependencies_fail_before_store_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "auth_service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=object(), agent_loop=_loop(),
                )


    def test_runtime_composes_authenticated_brain_task_api_only_with_host_authorizer(self):
        from api.agent_tasks import AuthenticatedAgentTaskAPI
        from core.executive import ExecutivePlanner

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            loop = _loop()
            protocol = loop.tool_protocol
            task_runtime = TaskExecutionRuntime(
                task_store=TaskStore(root / "tasks.sqlite"),
                execution_ledger=SQLiteToolExecutionLedger(str(root / "task-ledger.sqlite")),
                audit_log=SQLiteTaskToolAuditLog(str(root / "task-audit.sqlite")),
                tool_protocol=protocol,
                agent_loop=loop,
                tool_definitions=[],
                worker_id="runtime-brain-api",
                task_plan_handlers={"research": lambda **kwargs: {"status": "completed"}},
                task_plan_capabilities={"research": ("research",)},
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                task_execution_runtime=task_runtime,
                executive_planner=ExecutivePlanner(),
                task_plan_submission_authorize=lambda user, action, digest: (
                    action == "agent:plan" and bool(digest)
                ),
            )
            try:
                current = runtime.app
                found_brain_api = False
                visited = set()
                while current is not None and id(current) not in visited:
                    visited.add(id(current))
                    if isinstance(current, AuthenticatedAgentTaskAPI):
                        found_brain_api = True
                        break
                    current = getattr(current, "app", None)
                self.assertTrue(found_brain_api)
                self.assertIs(runtime.task_execution_runtime, task_runtime)
            finally:
                runtime.close()

    def test_asgi_lifespan_starts_and_stops_brain_worker_deployment(self):
        import asyncio
        from core.task_worker_deployment import TaskWorkerDeployment

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            loop = _loop()
            protocol = loop.tool_protocol
            store = TaskStore(root / "tasks.sqlite")
            task_runtime = TaskExecutionRuntime(
                task_store=store,
                execution_ledger=SQLiteToolExecutionLedger(str(root / "worker-ledger.sqlite")),
                audit_log=SQLiteTaskToolAuditLog(str(root / "worker-audit.sqlite")),
                tool_protocol=protocol, agent_loop=loop,
                tool_definitions=[], worker_id="lifespan-brain-worker",
            )
            task = store.submit(
                "agent", {"user_text": "lifespan worker test"},
                approval_required=False,
            )
            deployment = TaskWorkerDeployment(
                task_runtime, poll_interval=0.01, shutdown_timeout=2,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                task_execution_runtime=task_runtime,
                task_worker_deployment=deployment,
            )
            async def exercise_lifespan():
                messages = [
                    {"type": "lifespan.startup"},
                    {"type": "lifespan.shutdown"},
                ]
                sent = []
                async def receive():
                    if messages[0]["type"] == "lifespan.startup":
                        return messages.pop(0)
                    await asyncio.sleep(0.1)
                    return messages.pop(0)
                async def send(message):
                    sent.append(message)
                await runtime({"type": "lifespan"}, receive, send)
                return sent
            sent = asyncio.run(exercise_lifespan())
            self.assertEqual(
                [item["type"] for item in sent],
                ["lifespan.startup.complete", "lifespan.shutdown.complete"],
            )
            self.assertEqual(store.get(task["id"])["status"], "succeeded")
            self.assertEqual(deployment.health["status"], "stopped")

    def test_timed_out_task_worker_shutdown_can_be_retried_after_worker_exit(self):
        from core.task_worker_deployment import TaskWorkerDeployment

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            loop = _loop()
            task_runtime = TaskExecutionRuntime(
                task_store=TaskStore(root / "tasks.sqlite"),
                execution_ledger=SQLiteToolExecutionLedger(str(root / "task-ledger.sqlite")),
                audit_log=SQLiteTaskToolAuditLog(str(root / "task-audit.sqlite")),
                tool_protocol=loop.tool_protocol,
                agent_loop=loop,
                tool_definitions=[],
                worker_id="retryable-shutdown-worker",
            )

            class _RetryableDeployment(TaskWorkerDeployment):
                runtime = task_runtime

                def __init__(self):
                    self.stop_results = [False, True]

                @property
                def health(self):
                    return {"status": "stopping" if self.stop_results else "stopped"}

                def stop(self):
                    return self.stop_results.pop(0)

            deployment = _RetryableDeployment()
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
                task_execution_runtime=task_runtime,
                task_worker_deployment=deployment,
            )

            runtime.close()
            self.assertFalse(runtime._closed)
            self.assertEqual(runtime.health["task_worker_shutdown_error"], "task_worker_shutdown_timeout")
            self.assertEqual(task_runtime.health["status"], "ready")
            self.assertFalse(runtime._application_closed)
            self.assertFalse(runtime.application.closed)

            runtime.close()
            self.assertTrue(runtime._closed)
            self.assertIsNone(runtime.health["task_worker_shutdown_error"])
            self.assertEqual(task_runtime.health["status"], "closed")

    def test_runtime_rejects_partial_brain_task_api_configuration(self):
        from core.executive import ExecutivePlanner

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(ValueError, "configured together"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    executive_planner=ExecutivePlanner(),
                )



    def test_late_api_validation_failure_does_not_bind_caller_mcp_runtime(self):
        from unittest.mock import patch
        from core.mcp_runtime import MCPRuntimeService
        from core.mcp_tool_policy_store import SQLiteMCPToolPolicyStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite"), password_iterations=100_000,
            )
            mcp_runtime = MCPRuntimeService(
                connection_managers={},
                provider_configs={},
                policy_store=SQLiteMCPToolPolicyStore(str(root / "mcp-policy.sqlite")),
                audit_log=SQLiteApprovalAuditLog(str(root / "mcp-audit.sqlite")),
            )
            ledger = SQLiteToolExecutionLedger(str(root / "execution-ledger.sqlite"))

            with self.assertRaisesRegex(TypeError, "income_opportunities"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth,
                    agent_loop=_loop(),
                    mcp_runtime=mcp_runtime,
                    oauth_connections=SQLiteOAuthConnectionRegistry(str(root / "oauth.sqlite")),
                    tool_execution_ledger=ledger,
                    income_opportunities=object(),
                )

            self.assertIsNone(mcp_runtime._execution_ledger)
            self.assertIsNone(mcp_runtime.recovery_scanner)


    def test_api_composition_failure_restores_caller_mcp_bindings(self):
        from core.mcp_runtime import MCPRuntimeService
        from core.mcp_tool_policy_store import SQLiteMCPToolPolicyStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite"), password_iterations=100_000,
            )
            mcp_runtime = MCPRuntimeService(
                connection_managers={},
                provider_configs={},
                policy_store=SQLiteMCPToolPolicyStore(str(root / "mcp-policy.sqlite")),
                audit_log=SQLiteApprovalAuditLog(str(root / "mcp-audit.sqlite")),
            )
            ledger = SQLiteToolExecutionLedger(str(root / "execution-ledger.sqlite"))

            with patch(
                "api.runtime.build_conversation_application_runtime",
                side_effect=RuntimeError("injected_application_build_failure"),
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "injected_application_build_failure",
                ):
                    build_conversation_runtime(
                        {"storage_backend": "sqlite", "workspace": directory},
                        auth_service=auth,
                        agent_loop=_loop(),
                        mcp_runtime=mcp_runtime,
                        oauth_connections=SQLiteOAuthConnectionRegistry(str(root / "oauth.sqlite")),
                        oauth_disconnect_service_for_provider=lambda _provider: None,
                        tool_execution_ledger=ledger,
                    )

            self.assertIsNone(mcp_runtime._execution_ledger)
            self.assertIsNone(mcp_runtime.recovery_scanner)


    def test_api_failure_restores_existing_mcp_scanner_after_receipt_bind(self):
        import base64
        import os
        from unittest.mock import patch
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        from core.mcp_runtime import MCPRuntimeService
        from core.mcp_tool_policy_store import SQLiteMCPToolPolicyStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite"), password_iterations=100_000,
            )
            ledger = SQLiteToolExecutionLedger(str(root / "execution-ledger.sqlite"))
            mcp_runtime = MCPRuntimeService(
                connection_managers={},
                provider_configs={},
                policy_store=SQLiteMCPToolPolicyStore(str(root / "mcp-policy.sqlite")),
                audit_log=SQLiteApprovalAuditLog(str(root / "mcp-audit.sqlite")),
                execution_ledger=ledger,
            )
            original_scanner = mcp_runtime.recovery_scanner
            private_key = Ed25519PrivateKey.generate()
            public_key = private_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )

            with patch.dict(os.environ, {
                "YUKI_TEST_PROVIDER_RECEIPT_PUBLIC_KEY": base64.b64encode(
                    public_key,
                ).decode("ascii"),
            }):
                with patch(
                    "api.runtime.build_conversation_application_runtime",
                    side_effect=RuntimeError("injected_application_build_failure"),
                ):
                    with self.assertRaisesRegex(
                        RuntimeError, "injected_application_build_failure",
                    ):
                        build_conversation_runtime(
                            {
                                "storage_backend": "sqlite",
                                "workspace": directory,
                                "mcp_provider_receipt_store_path": str(root / "receipts.sqlite"),
                                "mcp_provider_receipt_key_refs": {
                                    ("provider", "account"):
                                        "YUKI_TEST_PROVIDER_RECEIPT_PUBLIC_KEY",
                                },
                            },
                            auth_service=auth,
                            agent_loop=_loop(),
                            mcp_runtime=mcp_runtime,
                            oauth_connections=SQLiteOAuthConnectionRegistry(str(root / "oauth.sqlite")),
                            oauth_disconnect_service_for_provider=lambda _provider: None,
                            tool_execution_ledger=ledger,
                        )

            self.assertIs(mcp_runtime.recovery_scanner, original_scanner)
            self.assertIs(original_scanner.execution_ledger, ledger)
            self.assertIsNone(mcp_runtime._provider_receipt_verifier)
            self.assertIsNone(original_scanner._provider_receipt_verifier)
            self.assertIsNone(mcp_runtime._provider_receipt_sink)
            self.assertFalse(hasattr(mcp_runtime, "_provider_receipt_store"))

if __name__ == "__main__":
    unittest.main()
