import tempfile
import unittest
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from api.runtime import ConversationRuntime
from api.memory import AuthenticatedMemoryAPI
from api.agents import AuthenticatedAgentRegistryAPI
from api import launcher as run_web
from yuki_cli import run_cli


class _Provider:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True

    def generate_chat(self, *, messages, tools, tool_choice="auto"):
        return {"text": "test response", "tool_calls": {"tool_calls": []}}

    def generate_chat_stream(self, *, messages, tools, tool_choice="auto"):
        yield {"type": "text_delta", "text": "test response"}



class _MemoryKeyProvider:
    def __init__(self):
        self.key = b"t" * 32

    def current_key(self):
        return "test-key-v1", self.key

    def get_key(self, key_id):
        if key_id != "test-key-v1":
            raise KeyError(key_id)
        return self.key


def _build_test_inference_jobs(database_path, pairing, *, reservation_service=None):
    from core.inference_runtime import build_inference_job_service
    return build_inference_job_service(
        str(database_path), pairing, key_provider=_MemoryKeyProvider(),
        reservation_service=reservation_service,
    )


class _FakeMemoryKeyring:
    def __init__(self):
        self.values = {}
        self.backend = SimpleNamespace(priority=1)

    def get_keyring(self):
        return self.backend

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[(service, account)] = value


class WebLauncherTests(unittest.TestCase):
    def test_create_app_composes_provider_auth_and_local_storage(self):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            self.skipTest("optional cryptography dependency not installed")
        from companion.secure_memory import EncryptedMemoryStore

        with tempfile.TemporaryDirectory() as directory:
            provider = _Provider()
            memory_keyring = _FakeMemoryKeyring()

            def encrypted_store(path, *, keyring_account):
                return EncryptedMemoryStore(
                    path, keyring_module=memory_keyring, aesgcm_class=AESGCM,
                    keyring_account=keyring_account,
                )
            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(run_web, "desktop_data_root", return_value=Path(directory) / ".yuki"), patch.object(
                run_web, "create_provider", return_value=provider
            ), patch.object(run_web, "build_inference_job_service", side_effect=_build_test_inference_jobs), patch.object(
                run_web, "EncryptedMemoryStore", new=encrypted_store,
            ), patch.object(
                run_web.DeviceResourceReservationService,
                "expire_stale_reservations",
                autospec=True,
            ) as expire_reservations:
                app = run_web.create_app()
            expire_reservations.assert_called_once()
            self.assertEqual(expire_reservations.call_args.kwargs, {"limit": 1000})
            self.assertIsInstance(app, ConversationRuntime)
            self.assertTrue((Path(directory) / ".yuki" / "auth.sqlite3").exists())
            memory_api = app.app
            while not isinstance(memory_api, AuthenticatedMemoryAPI):
                memory_api = memory_api.app
            self.assertFalse(memory_api.memory.status(SimpleNamespace(user_id="launcher-test-owner"))["enabled"])
            callback = app.application.conversations.memory_for_owner
            self.assertIs(callback.__self__, memory_api.memory)
            # Both authenticated memory and conversations must share the same
            # durable erasure fence in the standard launcher composition.
            self.assertEqual(
                Path(memory_api.memory._erasure_fence.database_path),
                Path(app.application.store.erasure_fence.database_path),
            )
            memory_owner = SimpleNamespace(user_id="launcher-erasure-owner")
            memory_api.memory.set_enabled(memory_owner, True)
            memory_api.memory.remember(memory_owner, "before erasure")
            app.application.store.fence_owner_work(
                owner_id=memory_owner.user_id, request_id="launcher-erasure-request",
            )
            from core.owner_erasure_fence import OwnerErasureTombstoned
            with self.assertRaises(OwnerErasureTombstoned):
                memory_api.memory.remember(memory_owner, "must be rejected")
            self.assertEqual(memory_api.memory.erase(memory_owner), {"deleted": 1})
            base_api = memory_api.app
            while not hasattr(base_api, "provider_selector"):
                base_api = base_api.app
            self.assertTrue(callable(base_api.provider_selector))
            self.assertTrue(callable(base_api.provider_catalog))
            agent_api = app.app
            while not isinstance(agent_api, AuthenticatedAgentRegistryAPI):
                agent_api = agent_api.app
            self.assertEqual(len(agent_api.agent_activation_registry.handler_bindings), 104)
            self.assertIs(
                agent_api.agent_activation_registry.catalog,
                agent_api.agent_manifest_store,
            )
            self.assertEqual(
                len(agent_api.coordinator.list_agents(actor_id="launcher-test-admin")),
                104,
            )
            self.assertEqual(agent_api.health_store.snapshot(), ())
            with self.assertRaises(PermissionError):
                agent_api.coordinator.runtime.enqueue(
                    actor_id="launcher-test-admin",
                    idempotency_key="hosted-runtime-must-deny-execution",
                    name="hosted-runtime-denied",
                    steps=[{
                        "name": "research", "action": "emit",
                        "argument": "must remain disabled",
                        "requires_approval": True,
                    }],
                )
            self.assertIsNone(
                agent_api.agent_activation_registry.resolve(agent_id="yuki_market_research")
            )
            app.close()
            self.assertTrue(provider.closed)

    def test_invalid_admin_bootstrap_closes_auth_resources(self):
        class Auth:
            def __init__(self, _path):
                self.closed = False

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as directory:
            auth = Auth(directory)
            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(
                run_web, "desktop_data_root", return_value=Path(directory) / ".yuki"
            ), patch.object(run_web, "BuiltInAuthService", return_value=auth), patch.dict(
                "os.environ", {
                    "YUKI_BOOTSTRAP_ADMIN_USERNAME": "partial-owner",
                    "YUKI_BOOTSTRAP_ADMIN_PASSWORD": "",
                }, clear=False
            ), patch.object(run_web, "create_provider") as create_provider:
                with self.assertRaisesRegex(RuntimeError, "Set both YUKI_BOOTSTRAP_ADMIN"):
                    run_web.create_app()
            self.assertTrue(auth.closed)
            create_provider.assert_not_called()

    def test_startup_failure_closes_provider_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = _Provider()
            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(run_web, "desktop_data_root", return_value=Path(directory) / ".yuki"), patch.object(
                run_web, "create_provider", return_value=provider
            ), patch.object(run_web, "build_inference_job_service", side_effect=_build_test_inference_jobs), patch(
                "api.runtime.build_conversation_application_runtime",
                side_effect=RuntimeError("simulated conversation startup failure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "simulated conversation startup failure"):
                    run_web.create_app()
            self.assertTrue(provider.closed)

    def test_startup_expiry_failure_closes_provider_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = _Provider()
            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(run_web, "desktop_data_root", return_value=Path(directory) / ".yuki"), patch.object(
                run_web, "create_provider", return_value=provider
            ), patch.object(run_web, "build_inference_job_service", side_effect=_build_test_inference_jobs), patch.object(
                run_web.DeviceResourceReservationService,
                "expire_stale_reservations",
                side_effect=RuntimeError("simulated reservation recovery failure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "simulated reservation recovery failure"):
                    run_web.create_app()
            self.assertTrue(provider.closed)

    def test_default_tool_policy_denies_all_tools(self):
        self.assertFalse(run_web.DenyAllTools.authorize_tool("anything"))

    def test_public_bind_is_rejected_even_when_legacy_opt_in_is_set(self):
        with patch.dict("os.environ", {
            "YUKI_WEB_HOST": "0.0.0.0",
            "YUKI_WEB_ALLOW_PUBLIC_BIND": "true",
            "YUKI_WEB_PORT": "8000",
        }), patch.object(run_web, "create_app") as create_app:
            with self.assertRaisesRegex(SystemExit, "loopback binding only"):
                run_web.main()
        create_app.assert_not_called()

    def test_launcher_closes_runtime_when_server_fails_before_lifespan(self):
        class Runtime:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        runtime = Runtime()
        fake_uvicorn = SimpleNamespace(
            run=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("bind failed"))
        )
        with patch.dict(sys.modules, {"uvicorn": fake_uvicorn}), patch.dict(
            "os.environ", {"YUKI_WEB_HOST": "127.0.0.1", "YUKI_WEB_PORT": "8000"}
        ), patch.object(run_web, "create_app", return_value=runtime):
            with self.assertRaisesRegex(OSError, "bind failed"):
                run_web.main()
        self.assertTrue(runtime.closed)

    def test_cli_bootstrap_account_can_authenticate_through_web_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / ".yuki"
            output = []
            password = "correct horse battery"
            with patch("yuki_cli.desktop_data_root", return_value=profile):
                code = run_cli(
                    ["auth", "bootstrap-admin"],
                    input_fn=lambda _prompt: "web-owner",
                    password_input=lambda _prompt: password,
                    output_fn=output.append,
                )
            self.assertEqual(code, 0, output)

            provider = _Provider()
            with patch.object(run_web, "load_config", return_value={
                "workspace": str(Path(directory) / "workspace"),
                "storage_backend": "sqlite", "provider": "openai",
            }), patch.object(
                run_web, "desktop_data_root", return_value=profile
            ), patch.object(run_web, "create_provider", return_value=provider), patch.object(
                run_web, "build_inference_job_service", side_effect=_build_test_inference_jobs
            ):
                app = run_web.create_app()
            try:
                api = app.app
                while not hasattr(api, "auth"):
                    api = api.app
                issued = api.auth.authenticate("web-owner", password)
                self.assertEqual(issued.user.username, "web-owner")
            finally:
                app.close()



    def test_launcher_uses_encrypted_owner_memory_at_rest(self):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            self.skipTest("optional cryptography dependency not installed")

        from companion.secure_memory import EncryptedMemoryStore

        class FakeKeyring:
            def __init__(self):
                self.values = {}
                self.backend = SimpleNamespace(priority=1)

            def get_keyring(self):
                return self.backend

            def get_password(self, service, account):
                return self.values.get((service, account))

            def set_password(self, service, account, value):
                self.values[(service, account)] = value

        with tempfile.TemporaryDirectory() as directory:
            provider = _Provider()
            keyring = FakeKeyring()

            def encrypted_store(path, *, keyring_account):
                return EncryptedMemoryStore(
                    path, keyring_module=keyring, aesgcm_class=AESGCM,
                    keyring_account=keyring_account,
                )

            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(
                run_web, "desktop_data_root", return_value=Path(directory) / ".yuki"
            ), patch.object(
                run_web, "create_provider", return_value=provider
            ), patch.object(
                run_web, "build_inference_job_service",
                side_effect=_build_test_inference_jobs,
            ), patch.object(
                run_web, "EncryptedMemoryStore", new=encrypted_store,
            ), patch.object(
                run_web.DeviceResourceReservationService,
                "expire_stale_reservations",
                autospec=True,
            ):
                app = run_web.create_app()

            try:
                memory_api = app.app
                while not isinstance(memory_api, AuthenticatedMemoryAPI):
                    memory_api = memory_api.app
                owner = SimpleNamespace(user_id="launcher-encrypted-owner")
                memory_api.memory.set_enabled(owner, True)
                secret = "launcher integration private memory"
                memory_api.memory.remember(owner, secret, category="note")

                files = list((Path(directory) / ".yuki" / "memory").rglob("memory.enc.json"))
                self.assertEqual(len(files), 1)
                stored = files[0].read_text(encoding="utf-8")
                self.assertNotIn(secret, stored)
                self.assertTrue(keyring.values)
                account = next(iter(keyring.values))[1]
                self.assertTrue(account.startswith("owner-"))
                self.assertNotIn(owner.user_id, account)
                self.assertEqual(memory_api.memory.list(owner)[0]["text"], secret)
            finally:
                app.close()

if __name__ == "__main__":
    unittest.main()
