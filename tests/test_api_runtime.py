import tempfile
import unittest
from pathlib import Path

from api.runtime import build_conversation_runtime
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.owner_device_authorization import AuthenticatedOwnerDeviceAuthorizationAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService, SingleOwnerAuthService
from core.owner_device_authorization import OwnerDeviceAuthorizationStore
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_provider_registry import OAuthProviderPresentation, PreparedOAuthProviderRegistry
from core.mcp_oauth_provider_bootstrap import PreparedOAuthProvider
from types import SimpleNamespace
from core.structured_tool_protocol import StructuredToolProtocol
from automation.agent_coordinator import SpecialistAgent
from automation.mission_runtime import build_single_owner_mission_runtime
from automation.initial_specialists import build_initial_specialist_cohort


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
            auth = SingleOwnerAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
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

    def test_runtime_shutdown_stops_composed_mission_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = SingleOwnerAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            auth.bootstrap_owner("owner", "a-long-test-password")
            specialists, roles = build_initial_specialist_cohort()
            mission = build_single_owner_mission_runtime(
                auth_service=auth,
                database_path=str(root / "missions.sqlite"),
                agents=specialists,
                provider_manager=type("ProviderManager", (), {
                    "create_selected_adapter": lambda self: type("Provider", (), {
                        "is_available": lambda self: True,
                        "generate": lambda self, prompt: "safe output",
                    })()
                })(),
                agent_roles=roles,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), mission_runtime=mission,
            )
            self.assertIs(runtime.mission_runtime, mission)
            self.assertIs(runtime.app.worker_event_store, mission.worker_event_store)
            self.assertEqual(runtime.app.worker_event_owner_id, mission.authorizer.owner_id)
            self.assertTrue(runtime.close())
            self.assertIsNone(mission.worker.run_once())
            self.assertTrue(runtime.close())

    def test_runtime_wires_authenticated_owner_execution_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            factory = lambda owner_id: _loop()
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), agent_loop_for_owner=factory,
            )
            self.assertIs(runtime.app.conversations.agent_loop_for_owner, factory)
            runtime.close()

    def test_runtime_rejects_invalid_owner_execution_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "agent_loop_for_owner"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), agent_loop_for_owner=object(),
                )

    def test_runtime_injects_provider_catalog_callback(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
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
            auth = SingleOwnerAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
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
            auth = SingleOwnerAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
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
            auth = SingleOwnerAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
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
            auth = SingleOwnerAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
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
            auth = SingleOwnerAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(ValueError, "requires authorization service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    oauth_provider_catalog=lambda: [],
                )

    def test_asgi_lifespan_closes_storage_on_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = SingleOwnerAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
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


    def test_runtime_mounts_owner_device_management_only_when_explicitly_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = SingleOwnerAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            store = OwnerDeviceAuthorizationStore(root / "owner-grants.sqlite")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                owner_device_authorization=store,
            )
            self.assertIsInstance(runtime.app, AuthenticatedOwnerDeviceAuthorizationAPI)
            self.assertIs(runtime.app.store, store)
            runtime.close()

    def test_runtime_rejects_invalid_owner_device_authorization_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(TypeError, "OwnerDeviceAuthorizationStore"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    owner_device_authorization=object(),
                )



    def test_runtime_rejects_multi_account_auth_service(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            with self.assertRaisesRegex(TypeError, "SingleOwnerAuthService"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                )
    def test_invalid_dependencies_fail_before_store_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "auth_service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=object(), agent_loop=_loop(),
                )

    def test_runtime_mounts_shared_single_owner_mission_composition(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = SingleOwnerAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            auth.bootstrap_owner("owner", "a-long-test-password")
            missions = build_single_owner_mission_runtime(
                auth_service=auth,
                database_path=str(root / "missions.sqlite"),
                agents=(SpecialistAgent(
                    "chief-of-staff", "Chief of Staff",
                    frozenset({"chief-of-staff"}), "emit",
                ),),
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(), mission_runtime=missions,
            )
            self.assertIs(runtime.app.agent_coordinator, missions.coordinator)
            self.assertIs(runtime.app.mission_proposals, missions.proposals)
            self.assertIs(runtime.app.mission_materializer, missions.materializer)
            self.assertIsNone(runtime.app.delegation_loop)
            runtime.close()

    def test_runtime_rejects_mission_composition_bound_to_another_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api_auth = SingleOwnerAuthService(str(root / "api-auth.sqlite"), password_iterations=100_000)
            api_auth.bootstrap_owner("api-owner", "a-long-test-password")
            other_auth = SingleOwnerAuthService(str(root / "other-auth.sqlite"), password_iterations=100_000)
            other_auth.bootstrap_owner("other-owner", "another-long-test-password")
            missions = build_single_owner_mission_runtime(
                auth_service=other_auth,
                database_path=str(root / "missions.sqlite"),
                agents=(SpecialistAgent(
                    "chief-of-staff", "Chief of Staff",
                    frozenset({"chief-of-staff"}), "emit",
                ),),
            )
            with self.assertRaisesRegex(ValueError, "authenticated single owner"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=api_auth, agent_loop=_loop(), mission_runtime=missions,
                )


if __name__ == "__main__":
    unittest.main()
