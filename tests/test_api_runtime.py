import tempfile
import unittest
from pathlib import Path

from api.runtime import build_conversation_runtime
from automation.agent_catalog import AgentManifestStore
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_provider_registry import OAuthProviderPresentation, PreparedOAuthProviderRegistry
from core.mcp_oauth_provider_bootstrap import PreparedOAuthProvider
from types import SimpleNamespace
from core.structured_tool_protocol import StructuredToolProtocol


class _NoApprovals:
    def authorize_tool(self, name):
        return False


def _loop():
    def model(**kwargs):
        return {"text": "Runtime ready", "tool_calls": {"tool_calls": []}}
    protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
    return AgentExecutionLoop(model, protocol)


class ConversationRuntimeTests(unittest.TestCase):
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

    def test_runtime_wires_authenticated_owner_execution_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            factory = lambda owner_id: _loop()
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), agent_loop_for_owner=factory,
            )
            self.assertIs(runtime.app.conversations.agent_loop_for_owner, factory)
            runtime.close()

    def test_runtime_wires_owner_scoped_memory_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            factory = lambda owner_id: None
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), memory_for_owner=factory,
            )
            self.assertIs(runtime.app.conversations.memory_for_owner, factory)
            runtime.close()

    def test_runtime_wires_memory_consent_store_to_authenticated_api(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            from companion.memory import MemoryConsentStore
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                memory_consent_store=consent,
            )
            self.assertIs(runtime.app.memory_consent_store, consent)
            from core.owner_memory_service import OwnerMemoryService
            self.assertIsInstance(runtime.app.memory_service, OwnerMemoryService)
            self.assertIs(
                runtime.app.conversations.memory_for_owner.__self__,
                runtime.app.memory_service,
            )
            runtime.close()

    def test_runtime_wires_request_scoped_tool_capability(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            capability = lambda user: SimpleNamespace(
                protocol=_loop().tool_protocol,
                tools_for_user=lambda _user: [],
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                tool_capability_for_user=capability,
            )
            self.assertIs(runtime.app.tool_capability_for_user, capability)
            runtime.close()

    def test_runtime_rejects_two_tool_binding_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(ValueError, "mutually exclusive"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    tools_for_user=lambda _user: [],
                    tool_capability_for_user=lambda _user: None,
                )

    def test_runtime_rejects_invalid_memory_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "memory_for_owner"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), memory_for_owner=object(),
                )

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

    def test_invalid_dependencies_fail_before_store_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "auth_service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=object(), agent_loop=_loop(),
                )

    def test_runtime_closes_owned_resources_in_reverse_order_and_retries_failures(self):
        class Resource:
            def __init__(self, name, events, fail_once=False):
                self.name, self.events, self.fail_once = name, events, fail_once
            def close(self):
                self.events.append(self.name)
                if self.fail_once:
                    self.fail_once = False
                    raise RuntimeError("temporary close failure")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            events = []
            first = Resource("first", events)
            second = Resource("second", events, fail_once=True)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                owned_resources=(first, second),
            )
            with self.assertRaisesRegex(RuntimeError, "API shutdown resource"):
                runtime.close()
            self.assertEqual(events, ["second", "first"])
            runtime.close()
            self.assertEqual(events, ["second", "first", "second"])
            self.assertTrue(runtime._closed)
            runtime.close()
            self.assertEqual(events, ["second", "first", "second"])



    def test_runtime_composes_authenticated_agent_manifest_api(self):
        from api.agents import AuthenticatedAgentRegistryAPI
        from automation.agent_catalog import AgentManifestStore
        from automation.agent_coordinator import SpecialistAgentCoordinator
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            tasks = TaskRuntime(
                WorkflowRunStore(str(root / "tasks.sqlite")),
                authorize=lambda *_args: True,
            )
            coordinator = SpecialistAgentCoordinator(
                tasks, str(root / "agents.sqlite"), (),
                authorize=lambda *_args: True,
            )
            catalog = AgentManifestStore(str(root / "catalog.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_coordinator=coordinator, agent_manifest_store=catalog,
            )
            self.assertIsInstance(runtime.app, AuthenticatedAgentRegistryAPI)
            self.assertIs(runtime.app.agent_manifest_store, catalog)
            self.assertIs(runtime.app.coordinator, coordinator)
            runtime.close()


    def test_runtime_composes_activation_registry_with_same_manifest_catalog(self):
        from api.agents import AuthenticatedAgentRegistryAPI
        from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
        from automation.agent_catalog import AgentManifestStore
        from automation.agent_coordinator import SpecialistAgentCoordinator
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            task_runtime = TaskRuntime(
                WorkflowRunStore(str(root / "tasks.sqlite")),
                authorize=lambda *_args: True,
            )
            coordinator = SpecialistAgentCoordinator(
                task_runtime, str(root / "agents.sqlite"), (),
                authorize=lambda *_args: True,
            )
            catalog = AgentManifestStore(str(root / "catalog.sqlite"))
            activations = AgentActivationRegistry(
                str(root / "activation.sqlite"), catalog,
                {"research": TrustedHandlerBinding(
                    lambda value: value, frozenset({"research"}), frozenset(),
                )},
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_coordinator=coordinator, agent_manifest_store=catalog,
                agent_activation_registry=activations,
            )
            self.assertIsInstance(runtime.app, AuthenticatedAgentRegistryAPI)
            self.assertIs(runtime.app.agent_activation_registry, activations)
            self.assertIs(runtime.app.agent_manifest_store, catalog)
            runtime.close()

    def test_runtime_rejects_activation_registry_for_different_catalog(self):
        from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
        from automation.agent_catalog import AgentManifestStore
        from automation.agent_coordinator import SpecialistAgentCoordinator
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            first = AgentManifestStore(str(root / "first.sqlite"))
            second = AgentManifestStore(str(root / "second.sqlite"))
            activations = AgentActivationRegistry(
                str(root / "activation.sqlite"), first,
                {"research": TrustedHandlerBinding(
                    lambda value: value, frozenset({"research"}), frozenset(),
                )},
            )
            coordinator = SpecialistAgentCoordinator(
                TaskRuntime(
                    WorkflowRunStore(str(root / "tasks.sqlite")),
                    authorize=lambda *_args: True,
                ),
                str(root / "agents.sqlite"), (),
                authorize=lambda *_args: True,
            )
            with self.assertRaisesRegex(ValueError, "same|configured"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    agent_coordinator=coordinator,
                    agent_manifest_store=second,
                    agent_activation_registry=activations,
                )

    def test_runtime_composes_worker_fleet_api_only_with_audit_store(self):
        from api.worker_fleet import AuthenticatedWorkerFleetAPI
        from automation.specialist_worker_deployment import SpecialistWorkerDeployment, SpecialistWorkerFleet
        from automation.worker_fleet_audit import WorkerFleetAuditStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            manager = type("Manager", (), {
                "snapshot": lambda self, *, worker_id: {
                    "worker_id": worker_id, "status": "not_managed",
                },
                "request_stop": lambda self, *, worker_id: {
                    "worker_id": worker_id, "status": "not_managed", "graceful": True,
                },
            })()
            deployment = SpecialistWorkerDeployment(
                worker=type("Worker", (), {"worker_id": "worker-a"})(),
                supervisor=object(), process_manager=manager,
            )
            fleet = SpecialistWorkerFleet((deployment,))
            audit = WorkerFleetAuditStore(str(root / "fleet-audit.sqlite"))
            with self.assertRaisesRegex(ValueError, "configured together"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), worker_fleet=fleet,
                )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                worker_fleet=fleet, worker_fleet_audit_store=audit,
            )
            self.assertIsInstance(runtime.app, AuthenticatedWorkerFleetAPI)
            self.assertIs(runtime.app.fleet, fleet)
            self.assertIs(runtime.app.audit_store, audit)
            runtime.close()

    def test_runtime_composes_authenticated_specialist_tool_audit_api(self):
        from api.specialist_tool_audit import AuthenticatedSpecialistToolAuditAPI
        from automation.specialist_tool_audit import SpecialistToolAuditStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            audit = SpecialistToolAuditStore(str(root / "specialist-audit.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                specialist_tool_audit_store=audit,
            )
            self.assertIsInstance(runtime.app, AuthenticatedSpecialistToolAuditAPI)
            self.assertIs(runtime.app.audit_store, audit)
            runtime.close()

    def test_runtime_composes_desired_state_deployment_supervisor(self):
        from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
        from automation.agent_catalog import AgentManifestStore
        from automation.agent_coordinator import SpecialistAgentCoordinator
        from automation.agent_deployment import AgentDeploymentSupervisor
        from automation.agent_health import AgentHealthStore
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            catalog = AgentManifestStore(str(root / "catalog.sqlite"))
            activations = AgentActivationRegistry(
                str(root / "activation.sqlite"), catalog,
                {"research": TrustedHandlerBinding(
                    lambda value: value, frozenset({"research"}), frozenset(),
                )},
            )
            health = AgentHealthStore(str(root / "health.sqlite"))
            deployment = AgentDeploymentSupervisor(
                str(root / "deployments.sqlite"), activations, health,
            )
            coordinator = SpecialistAgentCoordinator(
                TaskRuntime(
                    WorkflowRunStore(str(root / "tasks.sqlite")),
                    authorize=lambda *_args: True,
                ),
                str(root / "agents.sqlite"), (),
                authorize=lambda *_args: True,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_coordinator=coordinator, agent_manifest_store=catalog,
                agent_activation_registry=activations, agent_health_store=health,
                agent_deployment_supervisor=deployment,
            )
            self.assertIs(runtime.app.agent_deployment_supervisor, deployment)
            runtime.close()
    def test_runtime_rejects_manifest_catalog_without_coordinator(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            catalog = AgentManifestStore(str(root / "agents.sqlite"))
            with self.assertRaisesRegex(ValueError, "requires the specialist agent coordinator"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), agent_manifest_store=catalog,
                )


    def test_runtime_mounts_authenticated_event_inbox_only_when_store_is_injected(self):
        from api.events import AuthenticatedEventInboxAPI
        from automation.event_inbox import EventInboxStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            store = EventInboxStore(str(root / "events.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), event_inbox_store=store,
            )
            self.assertIsInstance(runtime.app, AuthenticatedEventInboxAPI)
            self.assertIs(runtime.app.store, store)
            runtime.close()

    def test_runtime_rejects_invalid_event_inbox_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "event_inbox_store"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), event_inbox_store=object(),
                )

    def test_runtime_requires_concrete_paired_device_services(self):
        from core.device_pairing import DevicePairingService
        from core.inference_jobs import InferenceJobService

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "device_pairing"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    device_pairing=object(), inference_jobs=object(),
                )

            pairing = DevicePairingService(root / "inference.sqlite")
            with self.assertRaisesRegex(TypeError, "inference_jobs"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    device_pairing=pairing, inference_jobs=object(),
                )

            other_pairing = DevicePairingService(root / "inference.sqlite")
            jobs = InferenceJobService(root / "inference.sqlite", other_pairing)
            with self.assertRaisesRegex(ValueError, "must use the configured device_pairing"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    device_pairing=pairing, inference_jobs=jobs,
                )


if __name__ == "__main__":
    unittest.main()
