import os
import asyncio
import tempfile
import sys
import unittest
from unittest.mock import patch, Mock
import json
import subprocess
from pathlib import Path

from api.runtime import ConversationRuntime, build_conversation_runtime
from core.conversation_application_runtime import ConversationApplicationRuntime
from companion.memory import MemoryConsentStore
from api.account_erasure import AuthenticatedAccountErasureAPI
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
from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService
from core.device_agent import DeviceAgentService
from core.inference_jobs import InferenceJobService
from core.inference_reservation_scheduler import InferenceReservationRecoveryScheduler
from core.owner_memory_service import OwnerMemoryService
from learning.service import OwnerLearningService
from core.conversation_store import ConversationStore
from core.account_erasure_scheduler import AccountErasureScheduler
from core.account_erasure_ledger import AccountErasureLedger
from core.account_erasure_supervisor import AccountErasureSupervisor
from core.guarded_tool_runtime import GuardedToolRuntime
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_provider_registry import OAuthProviderPresentation, PreparedOAuthProviderRegistry
from core.mcp_oauth_provider_bootstrap import PreparedOAuthProvider
from types import SimpleNamespace
from core.structured_tool_protocol import StructuredToolProtocol
from automation.learning_reconciliation import LearningReconciliationWorker
from automation.learning_reconciliation_supervisor import LearningReconciliationSupervisor


class _NoApprovals:
    def authorize_tool(self, name):
        return False


def _loop():
    def model(**kwargs):
        return {"text": "Runtime ready", "tool_calls": {"tool_calls": []}}
    protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
    return AgentExecutionLoop(model, protocol)


class ConversationRuntimeTests(unittest.TestCase):
    def test_runtime_rejects_reservation_scheduler_bound_to_different_jobs_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite"), password_iterations=100_000,
            )
            pairing = DevicePairingService(root / "pairing.sqlite")
            reservations = DeviceResourceReservationService(
                root / "reservations.sqlite", pairing_service=pairing,
            )
            # The production contract requires jobs and pairing to share a
            # database. Two service instances over that same database still
            # let this test prove the runtime rejects a scheduler bound to a
            # different service object.
            runtime_jobs = InferenceJobService(
                pairing.database_path, pairing,
                reservation_service=reservations,
            )
            scheduler_jobs = InferenceJobService(
                pairing.database_path, pairing,
                reservation_service=reservations,
            )
            scheduler = InferenceReservationRecoveryScheduler(scheduler_jobs)
            application = ConversationApplicationRuntime(
                conversations=Mock(),
                store=ConversationStore(root / "conversations.sqlite"),
            )

            with self.assertRaisesRegex(
                ValueError, "inference_reservation_scheduler_service_mismatch",
            ):
                ConversationRuntime(
                    lambda scope, receive, send: None,
                    application,
                    rate_limit_database_path=auth.database_path,
                    rate_limit_bucket_hasher=auth.rate_limit_bucket_hash,
                    device_pairing_service=pairing,
                    device_reservation_service=reservations,
                    inference_jobs=runtime_jobs,
                    inference_reservation_scheduler=scheduler,
                )

    def test_asgi_lifespan_starts_and_drains_inference_reservation_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite"), password_iterations=100_000,
            )
            pairing = DevicePairingService(root / "inference.sqlite")
            reservations = DeviceResourceReservationService(
                root / "reservations.sqlite", pairing_service=pairing,
            )
            cipher = SimpleNamespace(
                encrypt=lambda value, associated_data=None: ("test-key", b"x" * 32),
                decrypt=lambda key_id, value, associated_data=None: b"",
            )
            jobs = InferenceJobService(
                pairing.database_path, pairing, cipher=cipher,
                reservation_service=reservations,
            )
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                device_pairing=pairing, device_reservations=reservations,
                inference_jobs=jobs,
            )
            scheduler = runtime.configure_inference_reservation_recovery(
                interval_seconds=3600, batch_size=10,
            )
            messages = asyncio.Queue()
            messages.put_nowait({"type": "lifespan.startup"})
            sent = []

            async def send(message):
                sent.append(message)
                if message["type"] == "lifespan.startup.complete":
                    deadline = asyncio.get_running_loop().time() + 2
                    while scheduler.cycles_started < 1 and asyncio.get_running_loop().time() < deadline:
                        await asyncio.sleep(0.01)
                    messages.put_nowait({"type": "lifespan.shutdown"})

            asyncio.run(runtime({"type": "lifespan"}, messages.get, send))
            self.assertGreaterEqual(scheduler.cycles_started, 1)
            self.assertEqual(scheduler.cycles_failed, 0)
            self.assertEqual(
                scheduler.last_report,
                {
                    "reservation_intents_reconciled": 0,
                    "reservation_operations_reconciled": 0,
                },
            )
            self.assertFalse(scheduler.running)
            self.assertTrue(scheduler._closed)
            self.assertEqual(
                [message["type"] for message in sent],
                ["lifespan.startup.complete", "lifespan.shutdown.complete"],
            )
            self.assertTrue(runtime._closed)

    def test_asgi_lifespan_starts_and_drains_learning_reconciliation_supervisor(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                return {"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": 0}

        worker = LearningReconciliationWorker(
            Runtime(), owner_authorizer=lambda _owner: True,
        )
        supervisor = LearningReconciliationSupervisor(
            worker, owner_source=lambda: (), interval_seconds=60,
        )
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                learning_reconciliation_supervisor=supervisor,
            )
            messages = asyncio.Queue()
            messages.put_nowait({"type": "lifespan.startup"})
            sent = []

            async def send(message):
                sent.append(message)
                if message["type"] == "lifespan.startup.complete":
                    deadline = asyncio.get_running_loop().time() + 2
                    while supervisor.health()["runs"] < 1 and asyncio.get_running_loop().time() < deadline:
                        await asyncio.sleep(0.01)
                    messages.put_nowait({"type": "lifespan.shutdown"})

            asyncio.run(runtime({"type": "lifespan"}, messages.get, send))
            self.assertGreaterEqual(supervisor.health()["runs"], 1)
            self.assertEqual(supervisor.health()["state"], "closed")
            self.assertTrue(worker.closed)
            self.assertEqual(
                [message["type"] for message in sent],
                ["lifespan.startup.complete", "lifespan.shutdown.complete"],
            )

    def test_learning_reconciliation_supervisor_requires_async_shutdown(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                return {"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": 0}

        supervisor = LearningReconciliationSupervisor(
            LearningReconciliationWorker(Runtime(), owner_authorizer=lambda _owner: True),
            owner_source=lambda: (), interval_seconds=60,
        )
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                learning_reconciliation_supervisor=supervisor,
            )
            with self.assertRaisesRegex(
                RuntimeError, "async_runtime_shutdown_required_for_background_services"
            ):
                runtime.close()
            asyncio.run(runtime.aclose())
            self.assertEqual(supervisor.health()["state"], "closed")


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

    def test_runtime_requires_async_shutdown_for_injected_erasure_scheduler(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            ledger = AccountErasureLedger(str(Path(directory) / "account-erasure.sqlite3"))
            supervisor = Mock(spec=AccountErasureSupervisor)
            supervisor.ledger = ledger
            scheduler = AccountErasureScheduler(supervisor)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                account_erasure_scheduler=scheduler,
                account_erasure_ledger=ledger,
            )
            with self.assertRaisesRegex(
                RuntimeError, "async_runtime_shutdown_required_for_background_services"
            ):
                runtime.close()
            asyncio.run(runtime.aclose())
            supervisor.close.assert_called_once_with()
            self.assertTrue(runtime._closed)

    def test_asgi_lifespan_starts_and_drains_injected_erasure_scheduler(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            ledger = AccountErasureLedger(str(Path(directory) / "account-erasure.sqlite3"))
            supervisor = Mock(spec=AccountErasureSupervisor)
            supervisor.ledger = ledger
            scheduler = AccountErasureScheduler(supervisor, interval_seconds=3600)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                account_erasure_scheduler=scheduler,
                account_erasure_ledger=ledger,
            )
            self.assertIs(runtime.app.ledger, ledger)
            messages = asyncio.Queue()
            messages.put_nowait({"type": "lifespan.startup"})
            sent = []

            async def send(message):
                sent.append(message)
                if message["type"] == "lifespan.startup.complete":
                    # Give the newly-started scheduler a chance to begin its first
                    # bounded cycle before simulating the host shutdown event.
                    await asyncio.sleep(0.02)
                    messages.put_nowait({"type": "lifespan.shutdown"})

            asyncio.run(runtime({"type": "lifespan"}, messages.get, send))
            self.assertTrue(supervisor.run_service_cycle.called)
            supervisor.close.assert_called_once_with()
            self.assertEqual(
                [message["type"] for message in sent],
                ["lifespan.startup.complete", "lifespan.shutdown.complete"],
            )
            self.assertTrue(runtime._closed)


    def test_runtime_lifespan_supervises_device_revocation_and_drains_on_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            pairing = DevicePairingService(root / "pairing.sqlite")
            reservations = DeviceResourceReservationService(root / "reservations.sqlite")
            challenge = pairing.create_pairing_challenge("runtime-owner")
            device = pairing.pair_device(challenge.code, "worker").device
            reservations.publish_capacity(
                "runtime-owner", device.device_id,
                memory_bytes=4096, cpu_millicores=2000,
            )
            lease = reservations.reserve(
                "runtime-owner", device.device_id, "task-1",
                memory_bytes=512, cpu_millicores=250,
                idempotency_key="runtime-task-1",
            )
            self.assertTrue(pairing.revoke_device("runtime-owner", device.device_id))
            application = ConversationApplicationRuntime(
                conversations=Mock(),
                store=ConversationStore(root / "conversations.sqlite"),
            )
            runtime = ConversationRuntime(
                lambda scope, receive, send: None,
                application,
                rate_limit_database_path=auth.database_path,
                rate_limit_bucket_hasher=auth.rate_limit_bucket_hash,
                device_pairing_service=pairing,
                device_reservation_service=reservations,
            )
            scheduler = runtime.configure_device_revocation_supervision(
                interval_seconds=3600, batch_size=10,
            )
            self.assertIs(scheduler.reconciler.pairing, pairing)
            messages = asyncio.Queue()
            messages.put_nowait({"type": "lifespan.startup"})
            sent = []

            async def send(message):
                sent.append(message)
                if message["type"] == "lifespan.startup.complete":
                    for _ in range(100):
                        if not await asyncio.to_thread(pairing.pending_device_revocations):
                            break
                        await asyncio.sleep(0.01)
                    messages.put_nowait({"type": "lifespan.shutdown"})

            asyncio.run(runtime({"type": "lifespan"}, messages.get, send))
            self.assertEqual(pairing.pending_device_revocations(), [])
            self.assertEqual(
                reservations.get_reservation_by_id(
                    "runtime-owner", lease.reservation_id,
                )["status"],
                "released",
            )
            self.assertEqual(
                [message["type"] for message in sent],
                ["lifespan.startup.complete", "lifespan.shutdown.complete"],
            )
            self.assertTrue(runtime._closed)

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
            self.assertIsInstance(runtime.app.app, AuthenticatedSandboxExecutionAPI)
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

    def test_runtime_wires_owner_scoped_semantic_embedder_into_encrypted_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            class Consent:
                def is_enabled(self, owner_id):
                    return True
                def set_enabled(self, owner_id, enabled):
                    return None
            consent = Consent()
            provider_factory = lambda owner_id: None
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                memory_consent_store=consent,
                semantic_embedder_for_owner=provider_factory,
            )
            self.assertIs(
                runtime.owner_memory_service.semantic_embedder_for_owner,
                provider_factory,
            )
            runtime.close()

    def test_runtime_rejects_semantic_embedder_without_explicit_consent_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaisesRegex(ValueError, "semantic_memory_requires_explicit_owner_consent_store"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    semantic_embedder_for_owner=lambda owner_id: None,
                )

    def test_runtime_wires_memory_consent_store_to_authenticated_api(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            class Consent:
                def is_enabled(self, owner_id):
                    return False
                def set_enabled(self, owner_id, enabled):
                    return None
            consent = Consent()
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                memory_consent_store=consent,
            )
            self.assertIs(runtime.app.memory_consent_store, consent)
            self.assertIsInstance(runtime.app.memory_service, OwnerMemoryService)
            self.assertIs(
                runtime.app.conversations.memory_for_owner.__self__,
                runtime.app.memory_service,
            )
            runtime.close()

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
            self.assertIsInstance(runtime.app.app, AuthenticatedOAuthAuthorizationAPI)
            self.assertIsInstance(runtime.app.app.app, AuthenticatedOAuthConnectionAPI)
            self.assertIs(runtime.app.app._provider_catalog, catalog)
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
            self.assertIs(runtime.app.app._service_for_provider("example"), service)
            self.assertEqual(runtime.app.app._provider_catalog(), ({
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
            # The application borrows these resources; retain them until it closes.
            self.assertEqual(events, ["second"])
            runtime.close()
            self.assertEqual(events, ["second", "second", "first"])
            self.assertTrue(runtime._closed)
            runtime.close()
            self.assertEqual(events, ["second", "second", "first"])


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
            self.assertIsInstance(runtime.app.app, AuthenticatedAgentRegistryAPI)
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
            self.assertIsInstance(runtime.app.app, AuthenticatedAgentRegistryAPI)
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
            self.assertIsInstance(runtime.app.app, AuthenticatedEventInboxAPI)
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
            self.assertIsInstance(runtime.app.app, AuthenticatedSpecialistToolAuditAPI)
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
            self.assertIsInstance(runtime.app.app, AuthenticatedAgentRegistryAPI)
            self.assertIs(runtime.app.agent_deployment_supervisor, deployment)
            runtime.close()

    def test_runtime_binds_memory_and_learning_to_same_owner_work_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            memory_consent = MemoryConsentStore(root / "memory-consent.json")
            learning = OwnerLearningService(root / "learning")
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                memory_consent_store=memory_consent,
                learning_service=learning,
            )
            api = runtime.app.app
            self.assertIsInstance(api.memory_service, OwnerMemoryService)
            self.assertIs(api.memory_service.work_fence_store, runtime.store)
            self.assertIs(learning.work_fence_store, runtime.store)
            runtime.close()

    def test_runtime_rejects_learning_service_bound_to_different_owner_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            foreign_store = ConversationStore(str(root / "foreign.sqlite"))
            learning = OwnerLearningService(
                root / "learning", work_fence_store=foreign_store,
            )
            with self.assertRaisesRegex(ValueError, "share_conversation_owner_work_fence"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    learning_service=learning,
                )

    def test_runtime_rejects_scheduler_bound_to_different_erasure_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            runtime_ledger = AccountErasureLedger(str(Path(directory) / "runtime-erasure.sqlite3"))
            foreign_ledger = AccountErasureLedger(str(Path(directory) / "foreign-erasure.sqlite3"))
            supervisor = Mock(spec=AccountErasureSupervisor)
            supervisor.ledger = foreign_ledger
            scheduler = AccountErasureScheduler(supervisor)
            with self.assertRaisesRegex(ValueError, "must_share_runtime_ledger"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    account_erasure_scheduler=scheduler,
                    account_erasure_ledger=runtime_ledger,
                )

    def test_runtime_requires_explicit_ledger_for_injected_erasure_scheduler(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            supervisor = Mock(spec=AccountErasureSupervisor)
            supervisor.ledger = AccountErasureLedger(str(Path(directory) / "supervisor.sqlite3"))
            scheduler = AccountErasureScheduler(supervisor)
            with self.assertRaisesRegex(ValueError, "requires_explicit_shared_ledger"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(), account_erasure_scheduler=scheduler,
                )

    def test_runtime_mounts_authenticated_account_erasure_intake(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
            )
            self.assertIsInstance(runtime.app, AuthenticatedAccountErasureAPI)
            self.assertEqual(
                Path(runtime.app.ledger.database_path).resolve(),
                (root / "account-erasure.sqlite3").resolve(),
            )
            # The public ASGI surface exposes request/status intake only; the
            # trusted supervisor is not mounted as a user-selectable route.
            self.assertFalse(hasattr(runtime.app, "supervisor"))
            runtime.close()

class ReservationRuntimeCompositionTests(unittest.TestCase):
    def test_runtime_rejects_jobs_bound_to_different_reservation_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            pairing = DevicePairingService(str(root / "devices.sqlite"))
            cipher = SimpleNamespace(
                encrypt=lambda value, associated_data=None: ("key", b"x" * 32),
                decrypt=lambda key_id, value, associated_data=None: b"",
            )
            configured = DeviceResourceReservationService(root / "configured-reservations.sqlite")
            foreign = DeviceResourceReservationService(root / "foreign-reservations.sqlite")
            jobs = InferenceJobService(
                root / "devices.sqlite", pairing, cipher=cipher,
                reservation_service=foreign,
            )
            with self.assertRaisesRegex(ValueError, "configured_device_reservations"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    device_pairing=pairing, inference_jobs=jobs,
                    device_reservations=configured,
                )

    def test_runtime_rejects_reservations_without_inference_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            reservations = DeviceResourceReservationService(root / "reservations.sqlite")
            with self.assertRaisesRegex(ValueError, "require_inference_jobs"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    device_reservations=reservations,
                )

    def test_runtime_lifespan_recovers_device_capacity_outbox_and_drains_scheduler(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            pairing = DevicePairingService(root / "pairing.sqlite")
            reservations = DeviceResourceReservationService(
                root / "reservations.sqlite", pairing_service=pairing,
            )
            challenge = pairing.create_pairing_challenge("runtime-owner")
            credential = pairing.pair_device(challenge.code, "worker")
            agent = DeviceAgentService(
                root / "agent.sqlite", pairing, reservation_service=reservations,
            )
            original_publish = reservations._publish_sequenced_capacity_unfenced

            def unavailable(*args, **kwargs):
                raise OSError("simulated_ledger_unavailable")

            reservations._publish_sequenced_capacity_unfenced = unavailable
            agent.heartbeat(
                credential.token, sequence=5, status="idle",
                capabilities={
                    "cpu_millicores": 4000,
                    "ram_total_bytes": 8192,
                    "ram_available_bytes": 4096,
                    "gpus": [{"memory_total_bytes": 2048, "memory_available_bytes": 1024}],
                },
            )
            reservations._publish_sequenced_capacity_unfenced = original_publish
            self.assertIsNone(reservations.capacity_sequence(
                "runtime-owner", credential.device.device_id,
            ))
            application = ConversationApplicationRuntime(
                conversations=Mock(),
                store=ConversationStore(root / "conversations.sqlite"),
            )
            runtime = ConversationRuntime(
                lambda scope, receive, send: None,
                application,
                rate_limit_database_path=auth.database_path,
                rate_limit_bucket_hasher=auth.rate_limit_bucket_hash,
                device_pairing_service=pairing,
                device_reservation_service=reservations,
                device_agent_service=agent,
            )
            scheduler = runtime.configure_device_capacity_recovery(interval_seconds=3600)
            self.assertIs(scheduler.agent, agent)
            messages = asyncio.Queue()
            messages.put_nowait({"type": "lifespan.startup"})
            sent = []

            async def send(message):
                sent.append(message)
                if message["type"] == "lifespan.startup.complete":
                    for _ in range(100):
                        sequence = await asyncio.to_thread(
                            reservations.capacity_sequence,
                            "runtime-owner", credential.device.device_id,
                        )
                        if sequence == 5:
                            break
                        await asyncio.sleep(0.01)
                    messages.put_nowait({"type": "lifespan.shutdown"})

            asyncio.run(runtime({"type": "lifespan"}, messages.get, send))
            self.assertEqual(
                reservations.capacity_sequence("runtime-owner", credential.device.device_id),
                5,
            )
            self.assertEqual(agent.reconcile_pending_capacity()["scanned"], 0)
            self.assertFalse(scheduler.running)
            self.assertEqual(
                [message["type"] for message in sent],
                ["lifespan.startup.complete", "lifespan.shutdown.complete"],
            )


    def test_runtime_composes_skill_proposal_api_only_with_shared_auth(self):
        from api.skill_proposals import AuthenticatedSkillProposalAPI
        from core.authorized_skill_proposals import AuthorizedSkillProposalService
        from core.skill_improvement_proposals import SkillImprovementProposalStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            store = SkillImprovementProposalStore(root / "proposals.sqlite3")
            service = AuthorizedSkillProposalService(auth, store)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth, agent_loop=_loop(),
                skill_proposal_service=service,
            )
            self.assertIsInstance(runtime.app.app, AuthenticatedSkillProposalAPI)
            self.assertIs(runtime.app.app.service, service)
            runtime.close()

    def test_runtime_rejects_skill_proposal_service_with_different_auth(self):
        from core.authorized_skill_proposals import AuthorizedSkillProposalService
        from core.skill_improvement_proposals import SkillImprovementProposalStore

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            other_auth = BuiltInAuthService(str(root / "other-auth.sqlite"), password_iterations=100_000)
            service = AuthorizedSkillProposalService(
                other_auth, SkillImprovementProposalStore(root / "proposals.sqlite3"),
            )
            with self.assertRaisesRegex(ValueError, "runtime_auth_service"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth, agent_loop=_loop(),
                    skill_proposal_service=service,
                )

if __name__ == "__main__":
    unittest.main()


    def test_runtime_lifespan_recovers_device_capacity_outbox_and_drains_scheduler(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            pairing = DevicePairingService(root / "pairing.sqlite")
            reservations = DeviceResourceReservationService(
                root / "reservations.sqlite", pairing_service=pairing,
            )
            challenge = pairing.create_pairing_challenge("runtime-owner")
            credential = pairing.pair_device(challenge.code, "worker")
            agent = DeviceAgentService(
                root / "agent.sqlite", pairing, reservation_service=reservations,
            )
            original_publish = reservations._publish_sequenced_capacity_unfenced

            def unavailable(*args, **kwargs):
                raise OSError("simulated_ledger_unavailable")

            reservations._publish_sequenced_capacity_unfenced = unavailable
            agent.heartbeat(
                credential.token, sequence=5, status="idle",
                capabilities={
                    "cpu_millicores": 4000,
                    "ram_total_bytes": 8192,
                    "ram_available_bytes": 4096,
                    "gpus": [{"memory_total_bytes": 2048, "memory_available_bytes": 1024}],
                },
            )
            reservations._publish_sequenced_capacity_unfenced = original_publish
            self.assertIsNone(reservations.capacity_sequence(
                "runtime-owner", credential.device.device_id,
            ))
            application = ConversationApplicationRuntime(
                conversations=Mock(),
                store=ConversationStore(root / "conversations.sqlite"),
            )
            runtime = ConversationRuntime(
                lambda scope, receive, send: None,
                application,
                rate_limit_database_path=auth.database_path,
                rate_limit_bucket_hasher=auth.rate_limit_bucket_hash,
                device_pairing_service=pairing,
                device_reservation_service=reservations,
                device_agent_service=agent,
            )
            scheduler = runtime.configure_device_capacity_recovery(interval_seconds=3600)
            self.assertIs(scheduler.agent, agent)
            messages = asyncio.Queue()
            messages.put_nowait({"type": "lifespan.startup"})
            sent = []

            async def send(message):
                sent.append(message)
                if message["type"] == "lifespan.startup.complete":
                    for _ in range(100):
                        sequence = await asyncio.to_thread(
                            reservations.capacity_sequence,
                            "runtime-owner", credential.device.device_id,
                        )
                        if sequence == 5:
                            break
                        await asyncio.sleep(0.01)
                    messages.put_nowait({"type": "lifespan.shutdown"})

            asyncio.run(runtime({"type": "lifespan"}, messages.get, send))
            self.assertEqual(
                reservations.capacity_sequence("runtime-owner", credential.device.device_id),
                5,
            )
            self.assertEqual(agent.reconcile_pending_capacity()["scanned"], 0)
            self.assertFalse(scheduler.running)
            self.assertEqual(
                [message["type"] for message in sent],
                ["lifespan.startup.complete", "lifespan.shutdown.complete"],
            )
