import tempfile
import unittest
from pathlib import Path

from api.runtime import build_conversation_runtime
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.webhook_destinations import AuthenticatedWebhookDestinationAPI
from core.webhook_destination_registry import SQLiteWebhookDestinationRegistry
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.workspace_membership import SQLiteWorkspaceMembershipStore
from core.workspace_authorization import build_workspace_authorization
from core.income_opportunities import SQLiteIncomeOpportunityStore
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
            self.assertFalse(runtime.recovery_shutdown_event.is_set())
            runtime.close()
            runtime.close()
            self.assertTrue(runtime._closed)
            self.assertTrue(runtime.recovery_shutdown_event.is_set())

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

    def test_runtime_mounts_workspace_api_only_with_both_trusted_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            membership = SQLiteWorkspaceMembershipStore(
                auth.database_path,
                authorize=lambda actor, action, workspace: True,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                workspace_memberships=membership,
                workspace_authorize=lambda user, action, workspace: user.role == "admin",
            )
            self.assertIs(runtime.app.memberships, membership)
            runtime.close()

    def test_runtime_rejects_partial_workspace_api_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            membership = SQLiteWorkspaceMembershipStore(
                auth.database_path,
                authorize=lambda actor, action, workspace: True,
            )
            with self.assertRaisesRegex(ValueError, "requires workspace authorization"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    workspace_memberships=membership,
                )


    def test_runtime_wires_shared_workspace_policy_into_workspace_and_recovery_apis(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            admin = auth.bootstrap_admin("runtime-admin", "a secure runtime password")
            store, policy = build_workspace_authorization(
                auth,
                authorize_global=lambda user, action, workspace_id: (
                    user.role == "admin" and action == "workspace:create" and workspace_id is None
                ),
            )
            workspace_id = store.create_workspace(admin.user_id, "Runtime workspace")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                workspace_memberships=store, workspace_policy=policy,
            )
            try:
                self.assertIs(runtime.app.app.authorize_action.__self__, policy)
                self.assertTrue(runtime.app.authorize_recovery(admin, workspace_id))
                self.assertFalse(runtime.app.authorize_recovery(admin, "ws-" + "z" * 24))
                self.assertTrue(runtime.app.app.authorize_action(
                    admin, "workspace:members:manage", workspace_id,
                ))
            finally:
                runtime.close()

    def test_runtime_wires_workspace_policy_into_income_resource_api(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            admin = auth.bootstrap_admin("income-admin", "a secure income password")
            memberships, policy = build_workspace_authorization(
                auth,
                authorize_global=lambda user, action, workspace_id: (
                    user.role == "admin" and action == "workspace:create" and workspace_id is None
                ),
            )
            workspace_id = memberships.create_workspace(admin.user_id, "Income workspace")
            income = SQLiteIncomeOpportunityStore(str(Path(directory) / "income.sqlite"))
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                workspace_memberships=memberships, workspace_policy=policy,
                income_opportunities=income,
            )
            try:
                self.assertTrue(runtime.app.authorize_workspace(
                    admin, "income:read", workspace_id,
                ))
                self.assertFalse(runtime.app.authorize_workspace(
                    admin, "income:manage", "ws-" + "x" * 24,
                ))
            finally:
                runtime.close()

    def test_runtime_rejects_workspace_policy_for_different_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            store, policy = build_workspace_authorization(
                auth, authorize_global=lambda user, action, workspace_id: False,
            )
            other_store, _ = build_workspace_authorization(
                auth, authorize_global=lambda user, action, workspace_id: False,
            )
            with self.assertRaisesRegex(ValueError, "configured workspace_memberships"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    workspace_memberships=other_store, workspace_policy=policy,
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

    def test_runtime_mounts_webhook_destination_api_with_host_secret_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            memberships, policy = build_workspace_authorization(
                auth,
                authorize_global=lambda user, action, workspace_id: (
                    user.role == "admin" and action == "workspace:create" and workspace_id is None
                ),
            )
            registry = SQLiteWebhookDestinationRegistry(
                str(root / "webhook-destinations.sqlite"),
                authorize=policy.authorize_user,
                verify_endpoint=lambda url, challenge, secret_ref: True,
                allowed_hosts={"hooks.example.test"},
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                workspace_memberships=memberships, workspace_policy=policy,
                webhook_destinations=registry,
                webhook_secret_store=lambda actor, workspace, destination, secret: "host-secret-ref",
                webhook_secret_delete=lambda secret_ref: None,
            )
            try:
                current = runtime.app
                mounted = False
                while current is not None:
                    if isinstance(current, AuthenticatedWebhookDestinationAPI):
                        mounted = True
                        break
                    current = getattr(current, "app", None)
                self.assertTrue(mounted)
            finally:
                runtime.close()

    def test_runtime_rejects_webhook_destination_without_secret_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            memberships, policy = build_workspace_authorization(
                auth, authorize_global=lambda user, action, workspace_id: False,
            )
            registry = SQLiteWebhookDestinationRegistry(
                str(root / "webhook-destinations.sqlite"),
                authorize=policy.authorize_user,
                verify_endpoint=lambda url, challenge, secret_ref: True,
                allowed_hosts={"hooks.example.test"},
            )
            with self.assertRaisesRegex(ValueError, "host secret-store callbacks"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    workspace_memberships=memberships, workspace_policy=policy,
                    webhook_destinations=registry,
                )


if __name__ == "__main__":
    unittest.main()
