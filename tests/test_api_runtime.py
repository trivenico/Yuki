import tempfile
import unittest
from pathlib import Path

from api.runtime import build_conversation_runtime
from api.inference import AuthenticatedInferenceAPI
from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService
from core.inference_jobs import InferenceJobService
from api.agents import AuthenticatedAgentRegistryAPI
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from api.memory import AuthenticatedMemoryAPI
from api.proactive_preferences import AuthenticatedProactivePreferencesAPI
from api.proactive_alerts import AuthenticatedProactiveAlertsAPI
from api.tasks import AuthenticatedTaskAPI
from api.specialist_tool_audit import AuthenticatedSpecialistToolAuditAPI
from automation.specialist_tool_audit import SpecialistToolAuditStore
from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService
from api.skill_proposals import AuthenticatedSkillProposalAPI
from core.authorized_skill_proposals import AuthorizedSkillProposalService
from core.skill_improvement_proposals import SkillImprovementProposalStore
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.owner_erasure_fence import OwnerErasureFence
from core.proactive_preferences import ProactiveNotificationPreferences
from core.proactive_alerts import ProactiveAlertStore
from core.oauth_provider_registry import OAuthProviderPresentation, PreparedOAuthProviderRegistry
from core.mcp_oauth_provider_bootstrap import PreparedOAuthProvider
from types import SimpleNamespace
from core.structured_tool_protocol import StructuredToolProtocol
from core.resource_lifecycle import ResourceShutdownError


class _NoApprovals:
    def authorize_tool(self, name):
        return False


def _loop():
    def model(**kwargs):
        return {"text": "Runtime ready", "tool_calls": {"tool_calls": []}}
    protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
    return AgentExecutionLoop(model, protocol)


class ConversationRuntimeTests(unittest.TestCase):
    def test_runtime_mounts_authenticated_proactive_preferences_when_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"), password_iterations=100_000,
            )
            preferences = ProactiveNotificationPreferences(
                root / "proactive-preferences.sqlite3",
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                proactive_preferences=preferences,
            )
            self.assertIsInstance(runtime.app, AuthenticatedProactivePreferencesAPI)
            self.assertIs(runtime.app.preferences, preferences)
            runtime.close()

    def test_runtime_mounts_authenticated_proactive_alerts_when_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"), password_iterations=100_000,
            )
            alerts = ProactiveAlertStore(root / "proactive-alerts.sqlite3")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                proactive_alerts=alerts,
            )
            self.assertIsInstance(runtime.app, AuthenticatedProactiveAlertsAPI)
            self.assertIs(runtime.app.alerts, alerts)
            runtime.close()

    def test_runtime_composes_owner_memory_api_and_conversation_context(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            memory = OwnerMemoryService(root / "memory", MemoryConsentStore(root / "consent.json"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), memory_service=memory,
            )
            self.assertIsInstance(runtime.app, AuthenticatedMemoryAPI)
            self.assertIs(runtime.app.memory, memory)
            callback = runtime.application.conversations.memory_for_owner
            self.assertIs(callback.__self__, memory)
            self.assertEqual(callback.__func__, OwnerMemoryService.context_for_owner)
            runtime.close()

    def test_runtime_mounts_manifest_governance_without_worker_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite"), password_iterations=100_000
            )
            catalog = AgentManifestStore(str(root / "agent-manifests.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
                agent_manifest_store=catalog,
            )
            self.assertIsInstance(runtime.app, AuthenticatedAgentRegistryAPI)
            self.assertIs(runtime.app.agent_manifest_store, catalog)
            self.assertIsNone(runtime.app.coordinator)
            runtime.close()

    def test_runtime_composes_activation_api_with_exact_manifest_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite"), password_iterations=100_000
            )
            catalog = AgentManifestStore(str(root / "agent-manifests.sqlite"))
            activation = AgentActivationRegistry(
                str(root / "agent-activations.sqlite"), catalog,
                {"research": TrustedHandlerBinding(
                    lambda text: text, frozenset({"research"}), frozenset(),
                )},
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
                agent_manifest_store=catalog,
                agent_activation_registry=activation,
            )
            self.assertIsInstance(runtime.app, AuthenticatedAgentRegistryAPI)
            self.assertIs(runtime.app.agent_manifest_store, catalog)
            self.assertIs(runtime.app.agent_activation_registry, activation)
            self.assertIsNone(runtime.app.coordinator)
            runtime.close()

    def test_runtime_rejects_unreserved_inference_unless_host_explicitly_opts_in(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            pairing = DevicePairingService(root / "inference.sqlite")
            jobs = InferenceJobService(root / "inference.sqlite", pairing)

            with self.assertRaisesRegex(
                ValueError, "reservation_service_required_for_inference_runtime"
            ):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    device_pairing=pairing, inference_jobs=jobs,
                )

            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                device_pairing=pairing, inference_jobs=jobs,
                allow_unreserved_legacy_inference=True,
            )
            self.assertIsInstance(runtime.app, AuthenticatedInferenceAPI)
            self.assertIsNone(runtime.app.reservation_service)
            runtime.close()

    def test_runtime_mounts_inference_api_with_exact_reservation_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            pairing = DevicePairingService(root / "inference.sqlite")
            class TestCipher:
                def encrypt(self, plaintext, *, associated_data):
                    return "test-key", associated_data + b"\\x00" + plaintext
                def decrypt(self, key_id, ciphertext, *, associated_data):
                    prefix = associated_data + b"\\x00"
                    if key_id != "test-key" or not ciphertext.startswith(prefix):
                        raise ValueError("associated_data_mismatch")
                    return ciphertext[len(prefix):]
            reservations = DeviceResourceReservationService(
                str(root / "reservations.sqlite"), auth, pairing,
            )
            jobs = InferenceJobService(
                root / "inference.sqlite", pairing, cipher=TestCipher(),
                reservation_service=reservations,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                device_pairing=pairing, inference_jobs=jobs,
                reservation_service=reservations,
            )
            self.assertIsInstance(runtime.app, AuthenticatedInferenceAPI)
            self.assertIs(runtime.app.reservation_service, reservations)
            runtime.close()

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
            fence = OwnerErasureFence(root / "owner-erasure.sqlite3")
            registry = SQLiteOAuthConnectionRegistry(
                str(root / "oauth.sqlite"), erasure_fence=fence,
            )
            authorization_resolver = lambda provider: None
            disconnect_resolver = lambda provider: None
            catalog = lambda: [{"provider_id": "example", "available": False}]
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                oauth_connections=registry, owner_erasure_fence=fence,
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
            fence = OwnerErasureFence(root / "owner-erasure.sqlite3")
            registry = SQLiteOAuthConnectionRegistry(
                str(root / "oauth.sqlite"), erasure_fence=fence,
            )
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
                oauth_connections=registry, owner_erasure_fence=fence,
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

    def test_runtime_rejects_oauth_registry_without_shared_erasure_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            registry = SQLiteOAuthConnectionRegistry(str(root / "oauth.sqlite"))
            with self.assertRaisesRegex(ValueError, "shared owner_erasure_fence"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    oauth_connections=registry,
                    oauth_disconnect_service_for_provider=lambda provider: None,
                )

    def test_runtime_rejects_oauth_registry_with_different_erasure_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            registry_fence = OwnerErasureFence(root / "registry-erasure.sqlite3")
            runtime_fence = OwnerErasureFence(root / "runtime-erasure.sqlite3")
            registry = SQLiteOAuthConnectionRegistry(
                str(root / "oauth.sqlite"), erasure_fence=registry_fence,
            )
            with self.assertRaisesRegex(ValueError, "runtime owner erasure fence"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    oauth_connections=registry, owner_erasure_fence=runtime_fence,
                    oauth_disconnect_service_for_provider=lambda provider: None,
                )

    def test_runtime_rejects_registry_combined_with_explicit_oauth_resolver(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            fence = OwnerErasureFence(root / "owner-erasure.sqlite3")
            connection_registry = SQLiteOAuthConnectionRegistry(
                str(root / "oauth.sqlite"), erasure_fence=fence,
            )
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
                    oauth_connections=connection_registry, owner_erasure_fence=fence,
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

    def test_asgi_lifespan_reports_shutdown_failure_and_retains_retry(self):
        events = []

        class Resource:
            def __init__(self):
                self.fail_once = True

            def close(self):
                events.append("close")
                if self.fail_once:
                    self.fail_once = False
                    raise OSError("temporary shutdown failure")

        resource = Resource()
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                owned_resources=(resource,),
            )
            events_in = [
                {"type": "lifespan.startup"},
                {"type": "lifespan.shutdown"},
            ]
            sent = []

            async def receive():
                return events_in.pop(0)

            async def send(message):
                sent.append(message)

            import asyncio
            asyncio.run(runtime({"type": "lifespan"}, receive, send))

            self.assertEqual(sent, [
                {"type": "lifespan.startup.complete"},
                {
                    "type": "lifespan.shutdown.failed",
                    "message": (
                        "Yuki runtime shutdown failed; owned resources remain "
                        "available for retry."
                    ),
                },
            ])
            self.assertFalse(runtime._closed)
            self.assertEqual(events, ["close"])

            runtime.close()
            self.assertTrue(runtime._closed)
            self.assertEqual(events, ["close", "close"])

    def test_invalid_dependencies_fail_before_store_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "auth_service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=object(), agent_loop=_loop(),
                )

    def test_owned_resources_close_in_dependency_order_and_retry_failures(self):
        events = []

        class Resource:
            def __init__(self, name, fail_once=False):
                self.name = name
                self.fail_once = fail_once

            def close(self):
                events.append(self.name)
                if self.fail_once:
                    self.fail_once = False
                    raise OSError("temporary shutdown failure")

        provider = Resource("provider")
        manager = Resource("manager", fail_once=True)
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                owned_resources=(provider, manager),
            )
            with self.assertRaises(ResourceShutdownError):
                runtime.close()
            self.assertFalse(runtime._closed)
            self.assertEqual(events, ["manager"])

            runtime.close()
            self.assertTrue(runtime._closed)
            runtime.close()
            self.assertEqual(events, ["manager", "manager", "provider"])

    def test_validation_failure_closes_transferred_resources(self):
        class Resource:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        resource = Resource()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "auth_service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=object(), agent_loop=_loop(),
                    owned_resources=(resource,),
                )
        self.assertTrue(resource.closed)

    def test_validation_cleanup_failure_is_reported_without_hiding_original(self):
        class Resource:
            def close(self):
                raise OSError("close failed")

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "validation failed"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=object(), agent_loop=_loop(),
                    owned_resources=(Resource(),),
                )


    def test_runtime_mounts_owner_scoped_skill_proposal_api_with_exact_auth(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            store = SkillImprovementProposalStore(root / "proposals.sqlite")
            service = AuthorizedSkillProposalService(auth, store)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                skill_proposal_service=service,
            )
            self.assertIsInstance(runtime.app, AuthenticatedSkillProposalAPI)
            self.assertIs(runtime.app.service, service)
            runtime.close()

    def test_runtime_rejects_skill_proposal_service_with_different_auth(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            other_auth = BuiltInAuthService(str(root / "other-auth.sqlite"), password_iterations=100_000)
            service = AuthorizedSkillProposalService(
                other_auth, SkillImprovementProposalStore(root / "proposals.sqlite"),
            )
            with self.assertRaisesRegex(ValueError, "exact configured auth_service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    skill_proposal_service=service,
                )


    def test_runtime_mounts_authenticated_specialist_audit_api(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            audit_store = SpecialistToolAuditStore(str(root / "specialist-audit.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                specialist_tool_audit_store=audit_store,
            )
            self.assertIsInstance(runtime.app, AuthenticatedSpecialistToolAuditAPI)
            self.assertIs(runtime.app.store, audit_store)
            self.assertIs(runtime.app.auth, auth)
            runtime.close()

    def test_runtime_rejects_invalid_specialist_audit_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            with self.assertRaisesRegex(TypeError, "specialist_tool_audit_store"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    specialist_tool_audit_store=object(),
                )


    def test_runtime_composes_authenticated_specialist_manifest_api(self):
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


    def test_runtime_mounts_authenticated_owner_scoped_task_api(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            tasks = TaskRuntime(
                WorkflowRunStore(str(root / "tasks.sqlite")),
                authorize=auth.task_runtime_authorizer(),
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), task_runtime=tasks,
            )
            self.assertIsInstance(runtime.app, AuthenticatedTaskAPI)
            self.assertIs(runtime.app.tasks, tasks)
            self.assertIs(runtime.app.auth, auth)
            runtime.close()

    def test_runtime_rejects_invalid_task_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000,
            )
            with self.assertRaisesRegex(TypeError, "task_runtime"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), task_runtime=object(),
                )


    def test_runtime_mounts_owner_scoped_inference_metrics_api(self):
        from api.inference_metrics import AuthenticatedInferenceMetricsAPI
        from evaluation.inference_metrics import InferenceMetricsStore
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            metrics = InferenceMetricsStore(root / "metrics.sqlite3",
                authorize=lambda owner, action: auth.is_active_user(owner) and action == "inference_metrics:read")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), inference_metrics_store=metrics,
            )
            self.assertIsInstance(runtime.app, AuthenticatedInferenceMetricsAPI)
            self.assertIs(runtime.app.store, metrics)
            runtime.close()


if __name__ == "__main__":
    unittest.main()
