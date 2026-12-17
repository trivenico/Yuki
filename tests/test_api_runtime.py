import os
import tempfile
import sys
import unittest
from unittest.mock import patch
import json
import subprocess
from pathlib import Path

from api.runtime import build_conversation_runtime
from api.sandbox_execution import AuthenticatedSandboxExecutionAPI
from automation.sandbox_execution_runtime import build_sandbox_execution_runtime
from api.agents import AuthenticatedAgentRegistryAPI
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_deployment import AgentDeploymentSupervisor
from automation.agent_health import AgentHealthStore
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.event_inbox import EventInboxStore
from api.events import AuthenticatedEventInboxAPI
from api.specialist_tool_audit import AuthenticatedSpecialistToolAuditAPI
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.owner_memory_service import OwnerMemoryService
from learning.service import OwnerLearningService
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
    def test_startup_rollback_preserves_api_owned_resources_for_retry(self):
        from unittest.mock import patch

        class FlakyResource:
            def __init__(self):
                self.calls = 0

            def close(self):
                self.calls += 1
                if self.calls == 1:
                    raise OSError("temporary close failure")

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            resource = FlakyResource()
            startup_error = RuntimeError("application construction failed")
            with patch("api.runtime.build_conversation_application_runtime", side_effect=startup_error):
                with self.assertRaisesRegex(RuntimeError, "application construction failed") as caught:
                    build_conversation_runtime(
                        {"storage_backend": "sqlite", "workspace": directory},
                        auth_service=auth,
                        agent_loop=_loop(),
                        owned_resources=(resource,),
                    )
            self.assertIs(caught.exception, startup_error)
            self.assertTrue(getattr(startup_error, "yuki_owned_resources_rolled_back", False))
            self.assertEqual(resource.calls, 1)
            lifecycle = getattr(startup_error, "yuki_cleanup_lifecycle", None)
            self.assertIsNotNone(lifecycle)
            lifecycle.close()
            self.assertEqual(resource.calls, 2)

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

    @unittest.skipUnless(os.name == "posix", "sandbox runtime is POSIX-only")
    def test_runtime_mounts_and_owns_opt_in_sandbox_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            image = "registry.example/yuki@sha256:" + "a" * 64
            docker_info = json.dumps({
                "ServerVersion": "test-docker",
                "SecurityOptions": ["name=rootless", "name=seccomp"],
                "CgroupVersion": "2",
            })
            with patch(
                "core.sandbox_runtime.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [sys.executable, "info"], 0, stdout=docker_info, stderr="",
                ),
            ):
                sandbox_runtime = build_sandbox_execution_runtime({
                    "workspace": directory,
                    "sandbox_execution_enabled": True,
                    "sandbox_execution_allowed_images": [image],
                    "sandbox_execution_docker_binary": sys.executable,
                    "sandbox_execution_workspace": "sandbox-workspace",
                }, auth_service=auth)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                sandbox_execution_runtime=sandbox_runtime,
            )
            self.assertIsInstance(runtime.app, AuthenticatedSandboxExecutionAPI)
            runtime.close()
            self.assertTrue(sandbox_runtime._closed)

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
            class Consent:
                def is_enabled(self, owner_id):
                    return False
                def set_enabled(self, owner_id, enabled):
                    return None
            consent = Consent()
            coordinator = SimpleNamespace(
                acquire=lambda *args, **kwargs: None,
                protect=lambda *args, **kwargs: None,
                release=lambda *args, **kwargs: None,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                memory_consent_store=consent,
                memory_operation_coordinator=coordinator,
            )
            self.assertIs(runtime.app.memory_consent_store, consent)
            self.assertIsInstance(runtime.app.memory_service, OwnerMemoryService)
            self.assertIs(runtime.app.memory_service.operation_coordinator, coordinator)
            self.assertIs(
                runtime.app.conversations.memory_for_owner.__self__,
                runtime.app.memory_service,
            )
            runtime.close()

    def test_runtime_rejects_memory_without_owner_operation_coordinator(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            class Consent:
                def is_enabled(self, owner_id): return False
                def set_enabled(self, owner_id, enabled): return None
            with self.assertRaisesRegex(ValueError, "authenticated_memory_requires_owner_operation_coordinator"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), memory_consent_store=Consent(),
                )

    def test_runtime_wires_owner_learning_service_to_authenticated_api(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            learning = OwnerLearningService(Path(directory) / "learning")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                learning_service=learning,
            )
            self.assertIs(runtime.app.learning_service, learning)
            runtime.close()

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


    def test_hosted_inference_runtime_rejects_plaintext_job_storage(self):
        from core.device_pairing import DevicePairingService
        from core.inference_jobs import InferenceJobService
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "inference.sqlite")
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            pairing = DevicePairingService(database)
            jobs = InferenceJobService(database, pairing)
            with self.assertRaisesRegex(ValueError, "require authenticated payload encryption"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    device_pairing=pairing, inference_jobs=jobs,
                )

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
                agent_coordinator=coordinator,
                agent_manifest_store=catalog,
                agent_activation_registry=activations,
            )
            self.assertIsInstance(runtime.app, AuthenticatedAgentRegistryAPI)
            self.assertIs(runtime.app.agent_activation_registry, activations)
            self.assertIs(runtime.app.agent_manifest_store, catalog)
            runtime.close()

    def test_runtime_rejects_activation_registry_for_different_catalog(self):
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
            with self.assertRaisesRegex(ValueError, "same|configured"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    agent_coordinator=SpecialistAgentCoordinator(
                        TaskRuntime(WorkflowRunStore(str(root / "tasks.sqlite")), authorize=lambda *_args: True),
                        str(root / "agents.sqlite"), (), authorize=lambda *_args: True,
                    ),
                    agent_manifest_store=second,
                    agent_activation_registry=activations,
                )

    def test_runtime_composes_authenticated_event_inbox_api(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            event_store = EventInboxStore(str(root / "events.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                event_inbox_store=event_store,
            )
            self.assertIsInstance(runtime.app, AuthenticatedEventInboxAPI)
            self.assertIs(runtime.app.store, event_store)
            runtime.close()

    def test_runtime_rejects_invalid_event_inbox_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "event_inbox_store"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    event_inbox_store=object(),
                )

    def test_runtime_composes_authenticated_specialist_tool_audit_api(self):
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

    def test_runtime_rejects_invalid_specialist_audit_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "specialist_tool_audit_store"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    specialist_tool_audit_store=object(),
                )

    def test_runtime_composes_authenticated_deployment_supervisor(self):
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
            health = AgentHealthStore(str(root / "health.sqlite"))
            deployment = AgentDeploymentSupervisor(
                str(root / "deployment.sqlite"), activations, health,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                agent_coordinator=coordinator,
                agent_manifest_store=catalog,
                agent_activation_registry=activations,
                agent_health_store=health,
                agent_deployment_supervisor=deployment,
            )
            self.assertIsInstance(runtime.app, AuthenticatedAgentRegistryAPI)
            self.assertIs(runtime.app.agent_deployment_supervisor, deployment)
            health_results = runtime.storage_health_supervisor.start()
            self.assertEqual(
                {item.route_id for item in health_results},
                {
                    "conversation-primary-health",
                    "authentication-primary-health",
                    "task-lifecycle-primary-health",
                    "specialist-control-primary-health",
                },
            )
            self.assertTrue(all(item.healthy is True for item in health_results))
            runtime.close()



    def test_runtime_starts_storage_monitor_and_stops_it_before_resources(self):
        from core.storage_health import StorageHealthController
        from core.storage_health_supervisor import StorageHealthSupervisor
        from core.storage_routing import (
            DataClassification, DataLocality, StorageDomain, StorageOperation,
            StorageRegistration, StorageRegistry, StorageRequest, StorageRouteUnavailable,
            StorageRouter,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            registry = StorageRegistry()
            registry.register(StorageRegistration(
                route_id="conversation", domain=StorageDomain.CONVERSATION,
                service="conversation_repository", backend="sqlite",
                locality=DataLocality.LOCAL, repository=object(),
                capabilities=frozenset({StorageOperation.READ}),
                approved=True, healthy=True,
            ))
            request = StorageRequest(
                StorageDomain.CONVERSATION, DataClassification.LOCAL_ONLY,
                StorageOperation.READ, owner_id="owner-1",
            )
            router = StorageRouter(registry)
            supervisor = StorageHealthSupervisor(
                StorageHealthController(registry), {"conversation": lambda: True},
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                storage_health_supervisor=supervisor,
            )
            runtime.start()
            self.assertEqual(router.route(request).route_id, "conversation")
            runtime.close()
            with self.assertRaisesRegex(StorageRouteUnavailable, "not_healthy"):
                router.route(request)
            self.assertTrue(runtime._closed)

    def test_runtime_does_not_close_resources_when_health_monitor_cannot_stop(self):
        from core.storage_health import StorageHealthController
        from core.storage_health_supervisor import StorageHealthSupervisor
        from core.storage_routing import (
            DataLocality, StorageDomain, StorageOperation, StorageRegistration, StorageRegistry,
        )

        class Resource:
            def __init__(self):
                self.closed = False
            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            registry = StorageRegistry()
            registry.register(StorageRegistration(
                route_id="conversation", domain=StorageDomain.CONVERSATION,
                service="conversation_repository", backend="sqlite",
                locality=DataLocality.LOCAL, repository=object(),
                capabilities=frozenset({StorageOperation.READ}),
                approved=True, healthy=True,
            ))
            # A deliberately blocked probe exercises the retryable shutdown gate.
            from threading import Event
            entered, release = Event(), Event()
            def probe():
                entered.set()
                release.wait(3)
                return True
            supervisor = StorageHealthSupervisor(
                StorageHealthController(registry), {"conversation": probe},
                interval_seconds=1,
            )
            resource = Resource()
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                storage_health_supervisor=supervisor,
                owned_resources=(resource,),
            )
            runtime.start()
            # Wait for the periodic probe to enter, then let the first shutdown
            # time out while the worker is still using its dependency.
            self.assertTrue(entered.wait(2))
            original_stop = supervisor.stop
            with patch.object(supervisor, "stop", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "API shutdown resource cleanup failed") as caught:
                    runtime.close()
            self.assertRegex(str(caught.exception.__cause__.__cause__), "did_not_stop")
            self.assertFalse(resource.closed)
            release.set()
            with patch.object(supervisor, "stop", wraps=original_stop):
                runtime.close()
            self.assertTrue(resource.closed)


    def test_asgi_startup_fails_and_closes_resources_when_storage_probe_fails(self):
        import asyncio
        import tempfile
        from pathlib import Path
        from core.storage_health_composition import build_conversation_storage_health_supervisor

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
            )
            supervisor = build_conversation_storage_health_supervisor(runtime.store, auth)
            supervisor._probes["conversation-primary-health"] = lambda: False
            runtime.storage_health_supervisor = supervisor
            events = [{"type": "lifespan.startup"}]
            sent = []
            async def receive():
                return events.pop(0)
            async def send(message):
                sent.append(message)
            asyncio.run(runtime({"type": "lifespan"}, receive, send))
            self.assertEqual([message["type"] for message in sent], ["lifespan.startup.failed"])
            self.assertTrue(runtime._closed)
            self.assertEqual(supervisor.snapshot()[0].reason, "withdrawn")

if __name__ == "__main__":
    unittest.main()
