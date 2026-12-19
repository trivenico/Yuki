import importlib.util
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from pathlib import Path

from companion.application import CompanionApplicationService
from companion.conversation import ConversationReply
from companion.memory_consent import CompanionMemory
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.task_runtime import TaskRuntime
from automation.event_inbox import EventInboxStore
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService
from ui.desktop.auth import DesktopSessionManager
from ui.desktop.bootstrap import AuthenticatedDesktopIdentity
from ui.desktop.controller import DesktopCompanionController
from ui.desktop.remote import RemoteYukiOwnerClient
from ui.desktop.remote_credentials import RemoteDeviceCredentialStore


class FakeKeyring:
    def __init__(self):
        self.values = {}
    def set_password(self, service, account, value):
        self.values[(service, account)] = value
    def get_password(self, service, account):
        return self.values.get((service, account))
    def delete_password(self, service, account):
        self.values.pop((service, account), None)


class FakeProvider:
    def generate_chat(self, system, messages):
        if "tasks" in system.lower() or "plan" in system.lower():
            return '{"tasks":[{"task_id":"research","description":"Research the requested topic","required_capabilities":["research"],"depends_on":[]}]}'
        return "Yuki reply"


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.auth = BuiltInAuthService(str(Path(self.temp.name) / "auth.sqlite3"), password_iterations=100_000)
        self.auth.bootstrap_admin("desktop.admin", "A strong desktop password 4!")
        self.sessions = DesktopSessionManager(self.auth, FakeKeyring())
        self.identity = self.sessions.login("desktop.admin", "A strong desktop password 4!")
        self.memory = CompanionMemory()
        self.provider = FakeProvider()
        self.store = WorkflowRunStore(str(Path(self.temp.name) / "tasks.sqlite3"))
        self.event_inbox = EventInboxStore(str(Path(self.temp.name) / "events.sqlite3"))
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: actor == self.identity.actor_id,
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, str(Path(self.temp.name) / "tasks.sqlite3"),
            [SpecialistAgent("research", "Research specialist", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: actor == self.identity.actor_id,
        )
        self.app = CompanionApplicationService(
            self.provider, memory=self.memory,
            agent_coordinator=self.coordinator, task_runtime=self.runtime,
        )
        self.controller = DesktopCompanionController(
            self.app, self.identity, self.sessions,
            event_inbox_store=self.event_inbox,
        )

    def test_restore_rejects_active_workspace_as_destination(self):
        workspace = Path(self.temp.name) / "workspace"
        workspace.mkdir()
        self.controller.workspace_path = workspace
        with patch("ui.desktop.controller.desktop_data_root", return_value=Path(self.temp.name) / ".yuki"):
            with patch("ui.desktop.controller.restore_encrypted_backup") as restore:
                with self.assertRaisesRegex(ValueError, "active Yuki workspace"):
                    self.controller.restore_backup(
                        Path(self.temp.name) / "backup.yukibak",
                        workspace,
                        "a sufficiently long passphrase",
                    )
                restore.assert_not_called()

    def test_remote_pairing_vaults_token_and_revokes_before_local_delete(self):
        device_id = "dev_" + "a" * 32
        device_token = "d" * 43
        calls = []

        def transport(method, url, headers, body, timeout):
            calls.append((method, url, headers, body))
            if url.endswith("/v1/devices/pair"):
                return 201, (
                    b'{"device_token":"' + device_token.encode()
                    + b'","device":{"device_id":"' + device_id.encode()
                    + b'","name":"Windows workstation"}}'
                )
            if method == "DELETE":
                return 200, b'{"revoked":true}'
            if url.endswith("/v1/inference/jobs"):
                return 201, b'{"job":{"job_id":"' + b"a" * 32 + b'"}}'
            return 200, b'{"devices":[]}'

        remote = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32, transport=transport,
        )
        vault = RemoteDeviceCredentialStore(self.identity.actor_id, self.sessions.keyring)
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions,
            event_inbox_store=self.event_inbox,
            remote_device_store=vault,
            remote_owner_client=remote,
        )
        paired = controller.pair_remote_device("p" * 32, "Windows workstation")
        self.assertEqual(paired["device_id"], device_id)
        self.assertEqual(vault.get(device_id), device_token)
        job = controller.submit_remote_inference(
            model_id="local.default", device_id=device_id, input_text="hello",
        )
        self.assertEqual(job["job_id"], "a" * 32)
        self.assertTrue(controller.revoke_remote_device(device_id))
        self.assertIsNone(vault.get(device_id))
        self.assertEqual(calls[-1][0], "DELETE")

    def test_default_device_vault_is_scoped_to_authenticated_owner(self):
        device_id = "dev_" + "e" * 32
        token = "d" * 43
        self.controller.remote_device_store.save(device_id, token)
        self.assertEqual(self.controller.remote_device_store.get(device_id), token)
        other_owner = RemoteDeviceCredentialStore("different-owner", self.sessions.keyring)
        self.assertIsNone(other_owner.get(device_id))

    def test_remote_worker_requires_vaulted_device_and_uses_local_ollama_provider(self):
        device_id = "dev_" + "c" * 32
        token = "d" * 43
        self.controller.remote_device_store.save(device_id, token)
        expected = SimpleNamespace(claimed=True, job_id="a" * 32, status="succeeded")
        with patch("providers.ollama.OllamaProvider", FakeProvider), patch(
            "automation.remote_inference_client.RemoteInferenceJobClient"
        ) as client_type, patch(
            "automation.local_inference_worker.LocalInferenceWorker"
        ) as worker_type:
            worker_type.return_value.run_once.return_value = expected
            result = self.controller.run_remote_worker_once(
                base_url="https://yuki.example", device_id=device_id,
                model_id="local.default",
            )
        client_type.assert_called_once_with("https://yuki.example", token)
        worker_type.assert_called_once_with(
            client_type.return_value, token, {"local.default": self.provider},
        )
        self.assertIs(result, expected)

    def test_supervised_remote_worker_starts_with_owner_session_guard(self):
        device_id = "dev_" + "f" * 32
        token = "d" * 43
        self.controller.remote_device_store.save(device_id, token)
        supervisor = Mock()
        supervisor.running = False
        supervisor.health = SimpleNamespace(status="starting")
        with patch("providers.ollama.OllamaProvider", FakeProvider), patch(
            "automation.remote_inference_client.RemoteInferenceJobClient"
        ) as client_type, patch(
            "automation.local_inference_worker.LocalInferenceWorker"
        ) as worker_type, patch(
            "automation.remote_inference_supervisor.RemoteInferenceSupervisor",
            return_value=supervisor,
        ) as supervisor_type:
            result = self.controller.start_remote_worker(
                base_url="https://yuki.example", device_id=device_id,
                model_id="local.default",
            )
        self.assertEqual(result.status, "starting")
        supervisor.start.assert_called_once_with()
        args, kwargs = supervisor_type.call_args
        self.assertIs(args[0], worker_type.return_value)
        self.assertTrue(kwargs["authorization_check"]())
        self.auth.revoke_session(self.identity.session_id)
        self.assertFalse(kwargs["authorization_check"]())

    def test_remote_worker_stop_is_required_before_device_revocation(self):
        device_id = "dev_" + "g" * 32
        calls = []
        class Supervisor:
            running = True
            health = SimpleNamespace(status="running")
            def start(self): return None
            def stop(self, *, timeout=None):
                calls.append(("stop", timeout))
                return False
        remote = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=lambda *args: (calls.append(("cloud", args[0])) or (200, b'{"revoked":true}')),
        )
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions,
            remote_owner_client=remote, remote_worker_supervisor=Supervisor(),
        )
        controller._remote_worker_device_id = device_id
        with self.assertRaisesRegex(RuntimeError, "still stopping"):
            controller.revoke_remote_device(device_id)
        self.assertEqual(calls, [("stop", 120)])

    def test_remote_worker_rejects_device_without_vaulted_credential(self):
        with self.assertRaisesRegex(PermissionError, "securely stored credential"):
            self.controller.run_remote_worker_once(
                base_url="https://yuki.example", device_id="dev_" + "d" * 32,
                model_id="local.default",
            )

    def test_remote_pairing_and_jobs_require_live_local_session(self):
        calls = []
        remote = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=lambda *args: (calls.append(args) or (200, b'{"devices":[]}')),
        )
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions,
            event_inbox_store=self.event_inbox,
            remote_owner_client=remote,
        )
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            controller.list_remote_devices()
        self.assertEqual(calls, [])

    def test_remote_worker_health_requires_live_session(self):
        class Supervisor:
            running = False
            health = SimpleNamespace(status="stopped")
            def start(self): return None
            def stop(self, *, timeout=None): return True
        controller = DesktopCompanionController(self.app, self.identity, self.sessions, remote_worker_supervisor=Supervisor())
        self.assertEqual(controller.remote_worker_health().status, "stopped")
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            controller.remote_worker_health()

    def test_chat_uses_shared_application_service(self):
        self.assertEqual(self.controller.respond("hello"), "Yuki reply")
        self.assertEqual(self.app.session.conversation_turns, 1)

    def test_memory_context_is_explicit_and_revocable(self):
        self.assertFalse(self.controller.memory_context_enabled())
        self.controller.set_memory_context(True)
        self.assertTrue(self.controller.memory_context_enabled())
        self.controller.set_memory_context(False)
        self.assertFalse(self.controller.memory_context_enabled())

    def test_expired_session_blocks_chat_and_memory_changes(self):
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            self.controller.respond("hello")
        with self.assertRaises(PermissionError):
            self.controller.set_memory_context(True)
        with self.assertRaises(PermissionError):
            self.controller.memory_context_enabled()

    def test_specialist_catalog_is_exposed_only_for_live_authenticated_actor(self):
        agents = self.controller.list_specialists()
        self.assertEqual(agents[0]["agent_id"], "research")
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            self.controller.list_specialists()

    def test_plan_proposal_is_separate_from_dispatch(self):
        plan = self.controller.propose_agent_plan("Research this topic")
        self.assertEqual(len(plan.subtasks), 1)
        self.assertEqual(plan.subtasks[0].status, "pending")
        self.assertIsNone(plan.subtasks[0].task_id)
        inspected = self.controller.get_agent_plan(plan.plan_id)
        self.assertEqual(inspected.plan_id, plan.plan_id)
        dispatched = self.controller.dispatch_agent_plan(plan.plan_id)
        self.assertEqual(dispatched.subtasks[0].status, "queued")
        self.assertIsNotNone(dispatched.subtasks[0].task_id)

    def test_task_listing_uses_authenticated_actor(self):
        plan = self.controller.propose_agent_plan("Research this topic")
        dispatched = self.controller.dispatch_agent_plan(plan.plan_id)
        tasks = self.controller.list_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].task_id, dispatched.subtasks[0].task_id)
        updates = self.controller.task_progress(
            tasks[0].task_id, after_sequence=0, limit=50
        )
        self.assertTrue(updates)
        self.assertEqual(updates[0].task_id, tasks[0].task_id)
        self.assertTrue(updates[0].message.startswith("Started task:"))

    def test_task_definition_can_be_reviewed_and_approved_for_exact_version(self):
        task = self.runtime.enqueue(
            actor_id=self.identity.actor_id,
            idempotency_key="desktop-review-test",
            name="reviewable workflow",
            steps=[{
                "name": "inspect",
                "action": "emit",
                "argument": "target=staging; operation=read-only",
                "requires_approval": True,
            }],
        )
        self.assertEqual(task.state, "queued")
        reviewed = self.controller.get_task(task.task_id)
        self.assertEqual(reviewed.state, "queued")
        self.assertEqual(reviewed.steps[0]["action"], "emit")
        self.assertEqual(reviewed.steps[0]["argument"], "target=staging; operation=read-only")
        approved = self.controller.approve_task(
            task.task_id, expected_version=reviewed.version
        )
        self.assertEqual(approved.state, "queued")
        self.assertEqual(approved.version, reviewed.version + 2)  # state transition + durable approval event

    def test_task_definition_read_is_denied_after_session_expiry(self):
        task = self.runtime.enqueue(
            actor_id=self.identity.actor_id,
            idempotency_key="desktop-review-expiry",
            name="private workflow",
            steps=[{"name": "inspect", "action": "emit", "argument": "private", "requires_approval": True}],
        )
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            self.controller.get_task(task.task_id)

    def test_task_progress_is_denied_after_session_expiry(self):
        plan = self.controller.propose_agent_plan("Research this topic")
        dispatched = self.controller.dispatch_agent_plan(plan.plan_id)
        task_id = dispatched.subtasks[0].task_id
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            self.controller.task_progress(task_id)


    def test_migration_preview_and_execution_require_live_session(self):
        source = Path(self.temp.name) / "legacy"
        destination = Path(self.temp.name) / "migrated"
        source.mkdir()
        (source / "notes.txt").write_text("legacy")
        preview = self.controller.preview_migration(source, destination)
        self.assertEqual(preview.files, ("notes.txt",))
        result = self.controller.migrate_data(source, destination)
        self.assertEqual(result["files"][0]["path"], "notes.txt")
        self.assertEqual((destination / "notes.txt").read_text(), "legacy")
        self.assertTrue((source / "notes.txt").exists())
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            self.controller.preview_migration(source, destination)
        with self.assertRaises(PermissionError):
            self.controller.migrate_data(source, destination)

    def test_migration_rejects_active_profile_and_its_parent(self):
        source = Path(self.temp.name) / "legacy"
        source.mkdir()
        (source / "notes.txt").write_text("legacy")
        active = Path(self.temp.name) / "active-profile"
        active.mkdir()
        with patch("ui.desktop.controller.desktop_data_root", return_value=active):
            with self.assertRaises(ValueError):
                self.controller.preview_migration(source, active)
            with self.assertRaises(ValueError):
                self.controller.migrate_data(source, active.parent)

    def test_migration_rejects_symlink_destination(self):
        source = Path(self.temp.name) / "legacy"
        source.mkdir()
        (source / "notes.txt").write_text("legacy")
        actual = Path(self.temp.name) / "actual"
        actual.mkdir()
        link = Path(self.temp.name) / "linked"
        try:
            link.symlink_to(actual, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ValueError):
            self.controller.preview_migration(source, link)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "cryptography optional extra is not installed")
    def test_backup_and_restore_are_bound_to_live_session(self):
        profile = Path(self.temp.name) / "active-profile"
        profile.mkdir()
        (profile / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
        backup = Path(self.temp.name) / "profile.yukibak"
        restored = Path(self.temp.name) / "restored-profile"
        with patch("ui.desktop.controller.desktop_data_root", return_value=profile):
            created = self.controller.create_backup(backup, "a secure backup passphrase")
            self.assertEqual(created["file_count"], 1)
            result = self.controller.restore_backup(
                backup, restored, "a secure backup passphrase"
            )
        self.assertEqual(result["file_count"], 1)
        self.assertEqual((restored / ".yuki" / "settings.json").read_text(), '{"theme":"dark"}')
        self.assertTrue((profile / "settings.json").exists())

    def test_restore_refuses_active_profile_and_parent_directory(self):
        profile = Path(self.temp.name) / "active-profile"
        profile.mkdir()
        backup = Path(self.temp.name) / "backup.yukibak"
        with patch("ui.desktop.controller.desktop_data_root", return_value=profile):
            with self.assertRaises(ValueError):
                self.controller.restore_backup(backup, profile, "a secure backup passphrase")
            with self.assertRaises(ValueError):
                self.controller.restore_backup(backup, profile.parent, "a secure backup passphrase")

    def test_restore_rejects_symlinked_destination(self):
        profile = Path(self.temp.name) / "active-profile"
        profile.mkdir()
        destination = Path(self.temp.name) / "linked-restore"
        actual = Path(self.temp.name) / "actual-restore"
        actual.mkdir()
        try:
            destination.symlink_to(actual, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        with patch("ui.desktop.controller.desktop_data_root", return_value=profile):
            with self.assertRaises(ValueError):
                self.controller.restore_backup(
                    Path(self.temp.name) / "backup", destination,
                    "a secure backup passphrase",
                )

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "cryptography optional extra is not installed")
    def test_portable_key_is_not_exported_when_profile_has_no_memory_file(self):
        profile = Path(self.temp.name) / "empty-profile"
        profile.mkdir()
        backup = Path(self.temp.name) / "empty-profile.yukibak"
        with patch("ui.desktop.controller.desktop_data_root", return_value=profile):
            result = self.controller.create_backup(
                backup, "a secure backup passphrase", include_memory_key=True,
            )
        self.assertFalse(result["memory_key_included"])

    def test_backup_operations_require_live_session(self):
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            self.controller.create_backup(Path(self.temp.name) / "backup", "a secure backup passphrase")
        with self.assertRaises(PermissionError):
            self.controller.restore_backup(
                Path(self.temp.name) / "backup", Path(self.temp.name) / "restore",
                "a secure backup passphrase",
            )


    def test_logout_revokes_session_before_conversation_cleanup_failure(self):
        self.controller.set_memory_context(True)
        with patch.object(
            self.app, "reset_conversation", side_effect=RuntimeError("reset failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "logout operation"):
                self.controller.logout()
        self.assertIsNone(self.auth.resolve_session(self.identity.session_id))
        self.assertFalse(self.memory.context_enabled)

    def test_logout_attempts_memory_cleanup_when_session_revocation_fails(self):
        self.controller.set_memory_context(True)
        calls = []
        original_disable = self.memory.disable
        def record_disable():
            calls.append("memory")
            original_disable()
        with patch.object(
            self.sessions, "logout", side_effect=RuntimeError("revoke failed")
        ), patch.object(self.app, "reset_conversation", side_effect=lambda: calls.append("conversation")), patch.object(
            self.memory, "disable", side_effect=record_disable
        ):
            with self.assertRaisesRegex(RuntimeError, "logout operation"):
                self.controller.logout()
        self.assertEqual(calls, ["conversation", "memory"])
        self.assertFalse(self.memory.context_enabled)

    def test_logout_revokes_remote_cloud_session_and_clears_client(self):
        calls = []
        def transport(method, url, headers, body, timeout):
            calls.append((method, url, headers))
            return 200, b'{"logged_out":true}'
        remote = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32, transport=transport,
        )
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions,
            event_inbox_store=self.event_inbox,
            remote_owner_client=remote,
        )
        self.assertTrue(controller.logout())
        self.assertIsNone(controller.remote_owner_client)
        self.assertIsNone(remote.owner_token)
        self.assertEqual(calls[0][1], "https://yuki.example/v1/auth/logout")

    def test_logout_clears_session_conversation_and_memory_context(self):
        self.controller.set_memory_context(True)
        self.controller.respond("hello")
        self.assertTrue(self.controller.logout())
        self.assertFalse(self.memory.context_enabled)
        self.assertEqual(self.app.session.conversation_turns, 0)
        with self.assertRaises(PermissionError):
            self.controller.respond("after logout")


    def test_logout_cancels_tasks_approved_by_the_revoked_session(self):
        task = self.runtime.enqueue(
            actor_id=self.identity.actor_id,
            idempotency_key="desktop-logout-revokes-task",
            name="approved background work",
            steps=[{
                "name": "research",
                "action": "emit",
                "argument": "prepare a research summary",
                "requires_approval": True,
            }],
        )
        approved = self.controller.approve_task(
            task.task_id, expected_version=task.version,
        )
        self.assertEqual(approved.state, "queued")
        self.assertTrue(self.controller.logout())
        persisted = self.store.get(task.task_id)
        self.assertEqual(persisted.state, "cancelled")
        self.assertEqual(persisted.error_code, "session_revoked")
        self.assertEqual(
            self.store.list_task_events(task.task_id)[-1].payload["reason"],
            "session_revoked",
        )




    def test_event_inbox_metadata_is_scoped_to_live_authenticated_owner(self):
        definition = [{
            "name": "review-event", "action": "emit",
            "argument": "Review event metadata", "requires_approval": True,
        }]
        own = self.event_inbox.accept(
            owner_id=self.identity.actor_id, event_type="task.created",
            idempotency_key="desktop-event-one", payload={"task_ref": "task-ref-1"},
            workflow_name="event-review", definition=definition,
        )
        self.event_inbox.accept(
            owner_id="different-owner", event_type="task.created",
            idempotency_key="desktop-event-two", payload={"task_ref": "task-ref-2"},
            workflow_name="event-review", definition=definition,
        )

        listed = self.controller.list_events()
        self.assertEqual([event["event_id"] for event in listed], [own["event_id"]])
        self.assertEqual(self.controller.get_event(own["event_id"]), own)
        self.assertIsNone(self.controller.get_event("not-owned-event"))

    def test_event_inbox_reads_require_the_original_live_session(self):
        with self.assertRaisesRegex(TypeError, "event_inbox_store"):
            DesktopCompanionController(
                self.app, self.identity, self.sessions,
                event_inbox_store=object(),
            )
        self.assertTrue(self.sessions.logout())
        with self.assertRaises(PermissionError):
            self.controller.list_events()
        with self.assertRaises(PermissionError):
            self.controller.get_event("event-id")

    def test_worker_cycle_binds_claims_to_exact_authenticated_session(self):
        worker = SimpleNamespace(claim_owner_id=None, owner_id_provider=None)
        supervisor = SimpleNamespace(worker=worker, run_cycle=Mock(return_value="cycle-report"))
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions, worker_supervisor=supervisor,
        )
        self.assertEqual(worker.owner_id_provider(), self.identity.actor_id)
        self.assertEqual(controller.run_worker_cycle(), "cycle-report")
        supervisor.run_cycle.assert_called_once_with()
        self.assertEqual(worker.owner_id_provider(), self.identity.actor_id)

    def test_worker_owner_provider_fails_closed_after_logout_or_account_switch(self):
        worker = SimpleNamespace(claim_owner_id=None, owner_id_provider=None)
        supervisor = SimpleNamespace(worker=worker, run_cycle=Mock())
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions, worker_supervisor=supervisor,
        )
        self.assertTrue(self.sessions.logout())
        self.assertIsNone(worker.owner_id_provider())
        with self.assertRaises(PermissionError):
            controller.run_worker_cycle()
        supervisor.run_cycle.assert_not_called()

    def test_worker_cycle_revalidates_session_after_inflight_execution(self):
        worker = SimpleNamespace(claim_owner_id=None, owner_id_provider=None)
        def expire_during_cycle():
            self.sessions.logout()
            return "completed"
        supervisor = SimpleNamespace(
            worker=worker, run_cycle=Mock(side_effect=expire_during_cycle),
        )
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions, worker_supervisor=supervisor,
        )
        with self.assertRaises(PermissionError):
            controller.run_worker_cycle()
        self.assertIsNone(worker.owner_id_provider())

    def test_desktop_controller_rejects_worker_without_owner_binding_contract(self):
        with self.assertRaisesRegex(TypeError, "session-bound owner"):
            DesktopCompanionController(
                self.app, self.identity, self.sessions,
                worker_supervisor=SimpleNamespace(run_cycle=Mock()),
            )


if __name__ == "__main__":
    unittest.main()
