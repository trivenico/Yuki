import os
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from api import launcher
from automation.event_inbox import EventInboxStore
from core.account_erasure_scheduler import AccountErasureScheduler
from core.account_erasure_ledger import AccountErasureLedger
from core.account_erasure_supervisor import AccountErasureSupervisor




def _hosted_specialists():
    return SimpleNamespace(
        coordinator=object(), manifest_store=object(),
        activation_registry=object(), health_store=object(),
        deployment_supervisor=object(), tool_audit_store=object(),
        event_inbox_store=object(),
    )

class ApiLauncherTests(unittest.TestCase):
    def test_create_app_stops_before_database_initialization_for_empty_existing_store(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            damaged = workspace / "auth.sqlite3"
            damaged.touch()
            with patch.object(
                launcher, "_strict_security_required", return_value=False
            ), patch.object(
                launcher, "load_config",
                return_value={"workspace": directory, "storage_backend": "sqlite"},
            ), patch.object(
                launcher, "BuiltInAuthService"
            ) as auth_service:
                with self.assertRaisesRegex(RuntimeError, "authentication: An existing database is empty"):
                    launcher.create_app()

            auth_service.assert_not_called()
            self.assertEqual(damaged.stat().st_size, 0)

    def test_create_app_forwards_host_owned_oauth_erasure_service(self):
        import tempfile

        oauth_service = object()
        semantic_embedder_factory = lambda owner_id: None
        provider_runtime = SimpleNamespace(
            agent_loop=object(), catalog=lambda: [], select=lambda _name: {},
            adapter=SimpleNamespace(provider=object()),
            manager=object(), close=Mock(),
        )
        captured = {}
        with tempfile.TemporaryDirectory() as directory:
            def capture_runtime(*args, **kwargs):
                captured.update(kwargs)
                return object()

            with patch.object(
                launcher, "_strict_security_required", return_value=False
            ), patch.object(
                launcher, "load_config",
                return_value={"workspace": directory, "storage_backend": "sqlite"},
            ), patch.object(
                launcher, "BuiltInAuthService", return_value=object()
            ), patch.object(
                launcher, "build_provider_application_runtime", return_value=provider_runtime
            ), patch.object(
                launcher, "DevicePairingService", return_value=object()
            ), patch.object(
                launcher, "DeviceResourceReservationService", return_value=object()
            ), patch.object(
                launcher, "DeviceAgentService", return_value=object()
            ), patch.object(
                launcher, "build_inference_job_service", return_value=object()
            ), patch.object(
                launcher, "SQLiteIncomeOpportunityStore", return_value=object()
            ), patch.object(
                launcher, "build_hosted_specialist_runtime", return_value=_hosted_specialists()
            ), patch.object(
                launcher, "build_conversation_runtime", side_effect=capture_runtime
            ):
                launcher.create_app(
                    oauth_erasure_service=oauth_service,
                    semantic_embedder_for_owner=semantic_embedder_factory,
                )

        self.assertIs(captured["oauth_erasure_service"], oauth_service)
        self.assertIs(captured["semantic_embedder_for_owner"], semantic_embedder_factory)

    def test_create_app_passes_explicit_trusted_erasure_scheduler_to_runtime(self):
        import tempfile

        provider_runtime = SimpleNamespace(
            agent_loop=object(), catalog=lambda: [], select=lambda _name: {},
            adapter=SimpleNamespace(provider=object()),
            manager=object(), close=Mock(),
        )
        captured = {}
        with tempfile.TemporaryDirectory() as directory:
            ledger = AccountErasureLedger(str(Path(directory) / "account-erasure.sqlite3"))
            supervisor = Mock(spec=AccountErasureSupervisor)
            supervisor.ledger = ledger
            scheduler = AccountErasureScheduler(supervisor)

            def capture_runtime(*args, **kwargs):
                captured.update(kwargs)
                return object()

            with patch.object(
                launcher, "_strict_security_required", return_value=False
            ), patch.object(
                launcher, "load_config",
                return_value={"workspace": directory, "storage_backend": "sqlite"},
            ), patch.object(
                launcher, "BuiltInAuthService", return_value=object()
            ), patch.object(
                launcher, "build_provider_application_runtime", return_value=provider_runtime
            ), patch.object(
                launcher, "DevicePairingService", return_value=object()
            ), patch.object(
                launcher, "DeviceResourceReservationService", return_value=object()
            ), patch.object(
                launcher, "DeviceAgentService", return_value=object()
            ), patch.object(
                launcher, "build_inference_job_service", return_value=object()
            ), patch.object(
                launcher, "SQLiteIncomeOpportunityStore", return_value=object()
            ), patch.object(
                launcher, "build_hosted_specialist_runtime", return_value=_hosted_specialists()
            ), patch.object(
                launcher, "build_conversation_runtime", side_effect=capture_runtime
            ):
                launcher.create_app(
                    account_erasure_scheduler=scheduler,
                    account_erasure_ledger=ledger,
                )

            self.assertIs(captured["account_erasure_scheduler"], scheduler)
            self.assertIs(captured["account_erasure_ledger"], ledger)
            self.assertFalse(scheduler.running)
            asyncio.run(scheduler.close())
            supervisor.close.assert_called_once_with()

    def test_create_app_rejects_untrusted_erasure_scheduler_before_startup(self):
        with patch.object(launcher, "load_config") as load_config:
            with self.assertRaisesRegex(
                TypeError, "account_erasure_scheduler_must_be_trusted_scheduler"
            ):
                launcher.create_app(account_erasure_scheduler=object())
        load_config.assert_not_called()


    def test_create_app_rejects_erasure_scheduler_without_ledger_before_startup(self):
        supervisor = Mock(spec=AccountErasureSupervisor)
        scheduler = AccountErasureScheduler(supervisor)
        with patch.object(launcher, "load_config") as load_config:
            with self.assertRaisesRegex(
                ValueError, "account_erasure_scheduler_requires_explicit_shared_ledger"
            ):
                launcher.create_app(account_erasure_scheduler=scheduler)
        load_config.assert_not_called()
        asyncio.run(scheduler.close())

    def test_create_app_rejects_erasure_scheduler_with_foreign_ledger_before_startup(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            runtime_ledger = AccountErasureLedger(str(Path(directory) / "runtime.sqlite3"))
            foreign_ledger = AccountErasureLedger(str(Path(directory) / "foreign.sqlite3"))
            supervisor = Mock(spec=AccountErasureSupervisor)
            supervisor.ledger = foreign_ledger
            scheduler = AccountErasureScheduler(supervisor)
            with patch.object(launcher, "load_config") as load_config:
                with self.assertRaisesRegex(
                    ValueError, "account_erasure_scheduler_must_share_runtime_ledger"
                ):
                    launcher.create_app(
                        account_erasure_scheduler=scheduler,
                        account_erasure_ledger=runtime_ledger,
                    )
            load_config.assert_not_called()
            asyncio.run(scheduler.close())

    def test_create_app_creates_missing_workspace_components_as_private(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "private-parent" / "workspace"
            workspace_alias = Path(directory) / "unused" / ".." / "private-parent" / "workspace"
            with patch.object(
                launcher, "load_config", return_value={"workspace": str(workspace_alias)}
            ), patch.object(
                launcher, "BuiltInAuthService", side_effect=RuntimeError("stop after workspace setup")
            ) as auth_service:
                with self.assertRaisesRegex(RuntimeError, "stop after workspace setup"):
                    launcher.create_app()

            auth_service.assert_called_once()
            self.assertEqual(
                Path(auth_service.call_args.args[0]).resolve(),
                (workspace / "auth.sqlite3").resolve(),
            )
            self.assertTrue(workspace.is_dir())
            if os.name == "posix":
                self.assertEqual(os.stat(workspace).st_mode & 0o777, 0o700)
                self.assertEqual(os.stat(workspace.parent).st_mode & 0o777, 0o700)

    def test_create_app_closes_auth_if_provider_runtime_construction_fails(self):
        import tempfile
        auth = Mock()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            launcher, "load_config", return_value={"workspace": directory}
        ), patch.object(launcher, "BuiltInAuthService", return_value=auth), patch.object(
            launcher, "build_provider_application_runtime", side_effect=RuntimeError("provider failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "provider failed"):
                launcher.create_app()
        auth.close.assert_not_called()

    def test_create_app_closes_provider_runtime_if_api_composition_fails(self):
        import tempfile
        provider_runtime = Mock()
        provider_runtime.agent_loop = object()
        provider_runtime.catalog = Mock(return_value=[])
        provider_runtime.select = Mock(return_value={})
        with tempfile.TemporaryDirectory() as directory, patch.object(
            launcher, "load_config", return_value={"workspace": directory}
        ), patch.object(launcher, "BuiltInAuthService", return_value=object()), patch.object(
            launcher, "build_provider_application_runtime", return_value=provider_runtime
        ), patch.object(
            launcher, "DevicePairingService", return_value=object()
        ), patch.object(
            launcher, "DeviceResourceReservationService", return_value=object()
        ), patch.object(
            launcher, "DeviceAgentService", return_value=object()
        ), patch.object(launcher, "build_inference_job_service", return_value=object()), patch.object(
            launcher, "SQLiteIncomeOpportunityStore", return_value=object()
        ), patch.object(
            launcher, "build_hosted_specialist_runtime", return_value=_hosted_specialists()
        ), patch.object(
            launcher, "build_conversation_runtime", side_effect=RuntimeError("API failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "API failed"):
                launcher.create_app()
        provider_runtime.close.assert_called_once_with()

    def test_create_app_retains_retryable_provider_cleanup_when_pre_api_startup_fails(self):
        import tempfile

        class FlakyProviderRuntime:
            def __init__(self):
                self.calls = 0

            def close(self):
                self.calls += 1
                if self.calls == 1:
                    raise OSError("temporary provider close failure")

        provider_runtime = FlakyProviderRuntime()
        provider_runtime.agent_loop = object()
        provider_runtime.catalog = Mock(return_value=[])
        provider_runtime.select = Mock(return_value={})
        startup_error = RuntimeError("specialist construction failed")
        with tempfile.TemporaryDirectory() as directory, patch.object(
            launcher, "load_config", return_value={"workspace": directory}
        ), patch.object(
            launcher, "BuiltInAuthService", return_value=object()
        ), patch.object(
            launcher, "build_provider_application_runtime", return_value=provider_runtime
        ), patch.object(
            launcher, "DevicePairingService", side_effect=startup_error
        ):
            with self.assertRaisesRegex(RuntimeError, "specialist construction failed") as caught:
                launcher.create_app()
        self.assertIs(caught.exception, startup_error)
        lifecycle = getattr(startup_error, "yuki_cleanup_lifecycle", None)
        self.assertIsNotNone(lifecycle)
        self.assertEqual(provider_runtime.calls, 1)
        lifecycle.close()
        self.assertEqual(provider_runtime.calls, 2)

    def test_create_app_does_not_double_close_provider_after_api_rollback(self):
        import tempfile

        provider_runtime = Mock()
        provider_runtime.agent_loop = object()
        provider_runtime.catalog = Mock(return_value=[])
        provider_runtime.select = Mock(return_value={})
        startup_error = RuntimeError("API composition rolled back provider")
        startup_error.yuki_owned_resources_rolled_back = True
        with tempfile.TemporaryDirectory() as directory, patch.object(
            launcher, "load_config", return_value={"workspace": directory}
        ), patch.object(
            launcher, "BuiltInAuthService", return_value=object()
        ), patch.object(
            launcher, "build_provider_application_runtime", return_value=provider_runtime
        ), patch.object(
            launcher, "DevicePairingService", return_value=object()
        ), patch.object(
            launcher, "DeviceResourceReservationService", return_value=object()
        ), patch.object(
            launcher, "DeviceAgentService", return_value=object()
        ), patch.object(
            launcher, "build_inference_job_service", return_value=object()
        ), patch.object(
            launcher, "SQLiteIncomeOpportunityStore", return_value=object()
        ), patch.object(
            launcher, "build_hosted_specialist_runtime", return_value=_hosted_specialists()
        ), patch.object(
            launcher, "build_conversation_runtime", side_effect=startup_error
        ):
            with self.assertRaisesRegex(RuntimeError, "API composition rolled back provider"):
                launcher.create_app()
        provider_runtime.close.assert_not_called()

    def test_create_app_wires_persistent_owner_memory_with_consent_off_by_default(self):
        import tempfile
        from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory

        provider_runtime = Mock()
        provider_runtime.agent_loop = object()
        provider_runtime.catalog = Mock(return_value=[])
        provider_runtime.select = Mock(return_value={"name": "openai"})
        captured = {}
        specialists = _hosted_specialists()
        def build_runtime(*args, **kwargs):
            captured.update(kwargs)
            return object()

        with tempfile.TemporaryDirectory() as directory, patch.object(
            launcher, "load_config", return_value={"workspace": directory}
        ), patch.object(
            launcher, "BuiltInAuthService", return_value=object()
        ), patch.object(
            launcher, "build_provider_application_runtime", return_value=provider_runtime
        ), patch.object(
            launcher, "DevicePairingService", return_value=object()
        ), patch.object(
            launcher, "DeviceResourceReservationService", return_value=object()
        ), patch.object(
            launcher, "DeviceAgentService", return_value=object()
        ), patch.object(
            launcher, "build_inference_job_service", return_value=object()
        ), patch.object(
            launcher, "SQLiteIncomeOpportunityStore", return_value=object()
        ), patch.object(
            launcher, "build_hosted_specialist_runtime", return_value=specialists
        ), patch.object(
            launcher, "build_conversation_runtime", side_effect=build_runtime
        ):
            launcher.create_app()

        consent = captured["memory_consent_store"]
        memory_factory = captured["memory_for_owner"]
        self.assertIsInstance(consent, MemoryConsentStore)
        self.assertIsInstance(memory_factory, OwnerMemoryContextFactory)
        self.assertFalse(consent.is_enabled("first-owner"))
        self.assertFalse(consent.is_enabled("second-owner"))
        self.assertFalse(memory_factory("first-owner").context_enabled)
        self.assertIs(captured["agent_coordinator"], specialists.coordinator)
        self.assertIs(captured["agent_manifest_store"], specialists.manifest_store)
        self.assertIs(captured["agent_activation_registry"], specialists.activation_registry)
        self.assertIs(captured["agent_health_store"], specialists.health_store)
        self.assertIs(captured["agent_deployment_supervisor"], specialists.deployment_supervisor)
        self.assertIs(captured["specialist_tool_audit_store"], specialists.tool_audit_store)
        self.assertIs(captured["event_inbox_store"], specialists.event_inbox_store)

    def test_create_app_builds_real_hosted_specialist_control_plane(self):
        import tempfile
        from automation.agent_activation import AgentActivationRegistry
        from automation.agent_catalog import AgentManifestStore
        from automation.agent_coordinator import SpecialistAgentCoordinator
        from automation.agent_deployment import AgentDeploymentSupervisor
        from automation.agent_health import AgentHealthStore
        from automation.specialist_tool_audit import SpecialistToolAuditStore

        class Provider:
            def is_available(self):
                return True

            def generate(self, prompt):
                return "bounded test response"

        with tempfile.TemporaryDirectory() as directory:
            class ProviderManager:
                def create_selected_adapter(self, *, allow_cloud=False):
                    return Provider()

            provider_runtime = SimpleNamespace(
                adapter=SimpleNamespace(provider=Provider()),
                manager=ProviderManager(),
                agent_loop=object(), catalog=lambda: [], select=lambda _name: {},
                close=Mock(),
            )
            captured = {}
            def capture_runtime(*args, **kwargs):
                captured.update(kwargs)
                return object()

            with patch.object(
                launcher, "load_config",
                return_value={"workspace": directory, "storage_backend": "sqlite"},
            ), patch.object(
                launcher, "build_provider_application_runtime",
                return_value=provider_runtime,
            ), patch.object(
                launcher, "build_hosted_specialist_runtime",
                wraps=launcher.build_hosted_specialist_runtime,
            ) as build_specialists, patch.object(
                launcher, "build_inference_job_service", return_value=object(),
            ), patch.object(
                launcher, "build_conversation_runtime", side_effect=capture_runtime,
            ):
                launcher.create_app()

            self.assertIs(
                build_specialists.call_args.kwargs["provider_manager"],
                provider_runtime.manager,
            )

            self.assertIsInstance(captured["agent_coordinator"], SpecialistAgentCoordinator)
            self.assertIsInstance(captured["agent_manifest_store"], AgentManifestStore)
            self.assertIsInstance(captured["agent_activation_registry"], AgentActivationRegistry)
            self.assertIsInstance(captured["agent_health_store"], AgentHealthStore)
            self.assertIsInstance(captured["agent_deployment_supervisor"], AgentDeploymentSupervisor)
            self.assertIsInstance(captured["specialist_tool_audit_store"], SpecialistToolAuditStore)
            self.assertIsInstance(captured["event_inbox_store"], EventInboxStore)
            self.assertEqual(
                len(captured["agent_coordinator"].list_agents(actor_id="web-admin")), 104,
            )
            self.assertIsNone(captured["agent_activation_registry"].resolve(agent_id="research"))
            self.assertEqual(captured["agent_health_store"].snapshot(), ())
            self.assertEqual(captured["specialist_tool_audit_store"].get_status()["entries"], 0)

    def test_create_app_composes_shared_device_services_and_recovery_schedulers(self):
        import tempfile

        provider_runtime = SimpleNamespace(
            agent_loop=object(), catalog=lambda: [], select=lambda _name: {},
            adapter=SimpleNamespace(provider=object()), manager=object(), close=Mock(),
        )
        pairing = object()
        reservations = object()
        agent = object()
        jobs = object()
        runtime = SimpleNamespace(
            configure_device_revocation_supervision=Mock(),
            configure_device_capacity_recovery=Mock(),
            configure_inference_reservation_recovery=Mock(),
        )
        captured = {}

        def capture_runtime(*args, **kwargs):
            captured.update(kwargs)
            return runtime

        with tempfile.TemporaryDirectory() as directory, patch.object(
            launcher, "_strict_security_required", return_value=False
        ), patch.object(
            launcher, "load_config",
            return_value={"workspace": directory, "storage_backend": "sqlite"},
        ), patch.object(
            launcher, "BuiltInAuthService", return_value=object()
        ), patch.object(
            launcher, "build_provider_application_runtime", return_value=provider_runtime
        ), patch.object(
            launcher, "DevicePairingService", return_value=pairing
        ), patch.object(
            launcher, "DeviceResourceReservationService", return_value=reservations
        ) as build_reservations, patch.object(
            launcher, "DeviceAgentService", return_value=agent
        ) as build_agent, patch.object(
            launcher, "build_inference_job_service", return_value=jobs
        ) as build_jobs, patch.object(
            launcher, "SQLiteIncomeOpportunityStore", return_value=object()
        ), patch.object(
            launcher, "build_hosted_specialist_runtime", return_value=_hosted_specialists()
        ), patch.object(
            launcher, "build_conversation_runtime", side_effect=capture_runtime
        ):
            launcher.create_app()

        self.assertIs(captured["device_reservations"], reservations)
        self.assertIs(captured["device_agent"], agent)
        self.assertIs(captured["inference_jobs"], jobs)
        build_reservations.assert_called_once()
        self.assertEqual(build_reservations.call_args.kwargs["pairing_service"], pairing)
        build_agent.assert_called_once()
        self.assertIs(build_agent.call_args.kwargs["reservation_service"], reservations)
        build_jobs.assert_called_once()
        self.assertIs(build_jobs.call_args.kwargs["reservation_service"], reservations)
        runtime.configure_device_revocation_supervision.assert_called_once_with()
        runtime.configure_device_capacity_recovery.assert_called_once_with()
        runtime.configure_inference_reservation_recovery.assert_called_once_with()

    def test_default_bind_is_loopback_and_uses_configured_port(self):
        app = object()
        run = Mock()
        with patch.dict(os.environ, {}, clear=True), patch.object(
            launcher, "create_app", return_value=app
        ), patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}):
            self.assertEqual(launcher.main(), 0)
        run.assert_called_once_with(app, host="127.0.0.1", port=8000, lifespan="on")

    def test_public_bind_requires_explicit_reverse_proxy_opt_in(self):
        run = Mock()
        environment = {
            "YUKI_WEB_HOST": "0.0.0.0",
            "YUKI_WEB_PORT": "8000",
        }
        with patch.dict(os.environ, environment, clear=True), patch.object(
            launcher, "create_app"
        ) as create_app, patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}):
            with self.assertRaisesRegex(SystemExit, "Public binding is disabled"):
                launcher.main()
        create_app.assert_not_called()
        run.assert_not_called()

    def test_invalid_port_is_rejected_before_application_startup(self):
        run = Mock()
        environment = {"YUKI_WEB_PORT": "not-a-port"}
        with patch.dict(os.environ, environment, clear=True), patch.object(
            launcher, "create_app"
        ) as create_app, patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}):
            with self.assertRaisesRegex(SystemExit, "YUKI_WEB_PORT must be an integer"):
                launcher.main()
        create_app.assert_not_called()
        run.assert_not_called()

    def test_public_bind_can_only_be_enabled_explicitly(self):
        app = object()
        run = Mock()
        environment = {
            "YUKI_WEB_HOST": "0.0.0.0",
            "YUKI_WEB_PORT": "8443",
            "YUKI_WEB_ALLOW_PUBLIC_BIND": "true",
        }
        with patch.dict(os.environ, environment, clear=True), patch.object(
            launcher, "create_app", return_value=app
        ), patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}):
            self.assertEqual(launcher.main(), 0)
        run.assert_called_once_with(app, host="0.0.0.0", port=8443, lifespan="on")


    def test_strict_launcher_injects_only_owner_bound_context_required_knowledge_runtime(self):
        import tempfile
        from pathlib import Path
        from core.authorization import AuthorizationDecision, Principal
        from core.authorization_audit import SQLiteAuthorizationAuditLog
        from core.authorization_gateway import AuthorizationGateway
        from core.guarded_tool_runtime import GuardedToolRuntime
        from core.production_security import ProductionSecurityContext
        from core.structured_tool_protocol import StructuredToolProtocol
        from core.agent_execution_loop import AgentExecutionLoop

        class Policy:
            def authorize(self, request):
                return AuthorizationDecision(True, "decision-1", "policy-1", "allowed")

        class Anchor:
            def __init__(self):
                self.value = None
            def publish(self, checkpoint):
                self.value = checkpoint
            def latest(self):
                return self.value

        class Provider:
            model = "test-model"
            def generate_chat(self, **kwargs):
                return {"text": "ok", "tool_calls": {"tool_calls": []}}

        class KnowledgeHandler:
            def __call__(self, argument):
                raise PermissionError("trusted execution context required")
            def invoke_with_context(self, argument, context):
                return '{"trust":"untrusted_retrieval_evidence"}'

        with tempfile.TemporaryDirectory() as directory:
            audit = SQLiteAuthorizationAuditLog(str(Path(directory) / "audit.sqlite3"))
            anchor = Anchor()
            audit.publish_checkpoint(anchor)
            gateway = AuthorizationGateway(Policy(), audit=audit)
            security = ProductionSecurityContext(
                authorization_gateway=gateway,
                principal_for_actor=lambda owner: Principal(owner, "human"),
                principal_for_worker=lambda worker: Principal(
                    worker, "workload", tenant_id="owner", agent_id="worker"
                ),
                policy_revision="policy-1",
                audit_anchor=anchor,
            )
            provider_runtime = SimpleNamespace(
                adapter=Provider(),
                agent_loop=AgentExecutionLoop(
                    lambda **kwargs: {"text": "unused", "tool_calls": {"tool_calls": []}},
                    StructuredToolProtocol(GuardedToolRuntime(
                        {}, gateway, principal=Principal("owner", "human"),
                        policy_revision="policy-1",
                    )),
                ),
                catalog=lambda: [],
                select=lambda name: {"name": name},
                close=Mock(),
            )
            captured = {}
            owners = []

            def knowledge_factory(owner_id):
                owners.append(owner_id)
                principal = security.require_actor(owner_id)
                return GuardedToolRuntime(
                    {"knowledge_search": KnowledgeHandler()},
                    gateway,
                    principal=principal,
                    policy_revision=security.policy_revision,
                    context_required_tools=frozenset({"knowledge_search"}),
                    legacy_tools=frozenset(),
                )

            def build_runtime(*args, **kwargs):
                captured.update(kwargs)
                return object()

            with patch.object(
                launcher, "load_config",
                return_value={"workspace": directory, "storage_backend": "sqlite"},
            ), patch.object(
                launcher, "BuiltInAuthService",
                side_effect=lambda path: __import__("core.auth", fromlist=["BuiltInAuthService"]).BuiltInAuthService(
                    path, password_iterations=100_000
                ),
            ), patch.object(
                launcher, "build_provider_application_runtime", return_value=provider_runtime,
            ), patch.object(
                launcher, "build_conversation_runtime", side_effect=build_runtime,
            ):
                launcher.create_app(
                    production_security=security,
                    knowledge_tool_runtime_for_owner=knowledge_factory,
                )

            self.assertTrue(captured["knowledge_search_enabled"])
            from core.cloud_consent_approval import SQLiteOwnerApprovalReferenceStore
            from core.cloud_consent_store import CloudConsentGrantService
            approval_store = captured["cloud_consent_approval_store"]
            grant_service = captured["cloud_consent_grant_service"]
            self.assertIsInstance(approval_store, SQLiteOwnerApprovalReferenceStore)
            self.assertIsInstance(grant_service, CloudConsentGrantService)
            self.assertIs(grant_service._verify.__self__, approval_store)
            self.assertTrue((Path(directory) / "cloud-approvals.sqlite3").is_file())
            self.assertTrue((Path(directory) / "cloud-consent.sqlite3").is_file())
            self.assertTrue(grant_service._audit({
                "event": "cloud_consent_launcher_composition_test",
            }))
            self.assertTrue(audit.verify_chain())
            loop = captured["agent_loop_for_owner"]("alice")
            self.assertEqual(owners, ["alice"])
            self.assertEqual(
                loop.guarded_tool_runtime.tool_names, frozenset({"knowledge_search"})
            )
            self.assertEqual(
                loop.guarded_tool_runtime.context_required_tool_names,
                frozenset({"knowledge_search"}),
            )
            self.assertIs(loop.guarded_tool_runtime.authorization_gateway, gateway)
            self.assertEqual(loop.guarded_tool_runtime.principal, Principal("alice", "human"))


    def test_create_app_configures_opt_in_erasure_worker(self):
        import tempfile

        provider_runtime = SimpleNamespace(
            agent_loop=object(), catalog=lambda: [], select=lambda _name: {},
            adapter=SimpleNamespace(provider=object()),
            manager=object(), close=Mock(),
        )
        runtime = SimpleNamespace(
            configure_account_erasure_supervision=Mock(),
        )
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(
                launcher, "_strict_security_required", return_value=False
            ), patch.object(
                launcher, "load_config",
                return_value={"workspace": directory, "storage_backend": "sqlite"},
            ), patch.object(
                launcher, "BuiltInAuthService", return_value=object()
            ), patch.object(
                launcher, "build_provider_application_runtime", return_value=provider_runtime
            ), patch.object(
                launcher, "DevicePairingService", return_value=object()
            ), patch.object(
                launcher, "DeviceResourceReservationService", return_value=object()
            ), patch.object(
                launcher, "DeviceAgentService", return_value=object()
            ), patch.object(
                launcher, "build_inference_job_service", return_value=object()
            ), patch.object(
                launcher, "SQLiteIncomeOpportunityStore", return_value=object()
            ), patch.object(
                launcher, "build_hosted_specialist_runtime", return_value=_hosted_specialists()
            ), patch.object(
                launcher, "build_conversation_runtime", return_value=runtime
            ):
                result = launcher.create_app(
                    account_erasure_worker_id="host-yuki-erasure",
                    account_erasure_interval_seconds=12,
                )

        self.assertIs(result, runtime)
        runtime.configure_account_erasure_supervision.assert_called_once_with(
            worker_id="host-yuki-erasure",
            interval_seconds=12,
        )

    def test_create_app_rejects_uncomposed_production_erasure_worker(self):
        with patch.object(
            launcher, "_strict_security_required", return_value=True
        ), patch.object(launcher, "load_config") as load_config:
            with self.assertRaisesRegex(
                ValueError,
                "production_erasure_supervision_requires_host_composed_adapters",
            ):
                launcher.create_app(account_erasure_worker_id="host-yuki-erasure")
        load_config.assert_not_called()

    def test_create_app_builds_owner_scoped_skill_proposal_service(self):
        import tempfile
        from core.authorized_skill_proposals import AuthorizedSkillProposalService
        from core.auth import BuiltInAuthService

        provider_runtime = SimpleNamespace(
            agent_loop=object(), catalog=lambda: [], select=lambda _name: {},
            adapter=SimpleNamespace(provider=object()),
            manager=object(), close=Mock(),
        )
        captured = {}
        with tempfile.TemporaryDirectory() as directory:
            def capture_runtime(*args, **kwargs):
                captured.update(kwargs)
                return object()

            with patch.object(
                launcher, "_strict_security_required", return_value=False
            ), patch.object(
                launcher, "load_config",
                return_value={"workspace": directory, "storage_backend": "sqlite"},
            ), patch.object(
                launcher, "build_provider_application_runtime", return_value=provider_runtime
            ), patch.object(
                launcher, "DevicePairingService", return_value=object()
            ), patch.object(
                launcher, "DeviceResourceReservationService", return_value=object()
            ), patch.object(
                launcher, "DeviceAgentService", return_value=object()
            ), patch.object(
                launcher, "build_inference_job_service", return_value=object()
            ), patch.object(
                launcher, "SQLiteIncomeOpportunityStore", return_value=object()
            ), patch.object(
                launcher, "build_hosted_specialist_runtime", return_value=_hosted_specialists()
            ), patch.object(
                launcher, "build_conversation_runtime", side_effect=capture_runtime
            ):
                launcher.create_app()

            service = captured["skill_proposal_service"]
            self.assertIsInstance(service, AuthorizedSkillProposalService)
            self.assertIsInstance(service.auth, BuiltInAuthService)
            self.assertTrue((Path(directory) / "skill-proposals.sqlite3").is_file())
            self.assertTrue((Path(directory) / "skill-artifacts").is_dir())
            self.assertTrue((Path(directory) / "skill-evidence").is_dir())

if __name__ == "__main__":
    unittest.main()
