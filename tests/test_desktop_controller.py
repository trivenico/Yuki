import hashlib
import importlib.util
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from companion.application import CompanionApplicationService
from companion.conversation import ConversationReply
from companion.memory_consent import CompanionMemory
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.specialist_catalog import build_specialist_agents
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService
from ui.desktop.auth import DesktopSessionManager
from ui.desktop.bootstrap import AuthenticatedDesktopIdentity
from ui.desktop.controller import DesktopCompanionController
from core.skill_install_approval import LocalSkillInstallApprovalStore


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
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: actor == self.identity.actor_id,
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, str(Path(self.temp.name) / "tasks.sqlite3"),
            [
                SpecialistAgent("research", "Research specialist", frozenset({"research"}), "emit"),
                *build_specialist_agents(),
            ],
            authorize=lambda actor, action, resource: actor == self.identity.actor_id,
        )
        self.app = CompanionApplicationService(
            self.provider, memory=self.memory,
            agent_coordinator=self.coordinator, task_runtime=self.runtime,
        )
        self.controller = DesktopCompanionController(self.app, self.identity, self.sessions)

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

    def test_restore_import_uses_live_authenticated_actor_identity(self):
        profile = Path(self.temp.name) / "active-profile"
        profile.mkdir()
        destination = Path(self.temp.name) / "restored-profile"
        backup = Path(self.temp.name) / "profile.yukibak"
        keyring = self.sessions.keyring
        with patch("ui.desktop.controller.desktop_data_root", return_value=profile):
            with patch("ui.desktop.auth.load_os_keyring", return_value=keyring) as load_keyring:
                with patch("ui.desktop.controller.restore_encrypted_backup", return_value={"file_count": 1}) as restore:
                    result = self.controller.restore_backup(
                        backup, destination, "a sufficiently long passphrase",
                        import_memory_key=True,
                    )
        self.assertEqual(result["file_count"], 1)
        load_keyring.assert_called_once_with()
        kwargs = restore.call_args.kwargs
        self.assertIs(kwargs["keyring_module"], keyring)
        self.assertTrue(kwargs["import_memory_key"])
        self.assertEqual(kwargs["memory_actor_id"], self.identity.actor_id)

    def test_restore_without_opt_in_does_not_load_keyring_or_bind_memory_actor(self):
        profile = Path(self.temp.name) / "active-profile"
        profile.mkdir()
        destination = Path(self.temp.name) / "restored-profile"
        backup = Path(self.temp.name) / "profile.yukibak"
        with patch("ui.desktop.controller.desktop_data_root", return_value=profile):
            with patch("ui.desktop.auth.load_os_keyring") as load_keyring:
                with patch("ui.desktop.controller.restore_encrypted_backup", return_value={"file_count": 1}) as restore:
                    self.controller.restore_backup(
                        backup, destination, "a sufficiently long passphrase",
                        import_memory_key=False,
                    )
        load_keyring.assert_not_called()
        kwargs = restore.call_args.kwargs
        self.assertIsNone(kwargs["keyring_module"])
        self.assertFalse(kwargs["import_memory_key"])
        self.assertIsNone(kwargs["memory_actor_id"])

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
        self.assertIn("research", {item["agent_id"] for item in agents})
        self.assertEqual(len(agents), 101)
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            self.controller.list_specialists()

    def test_worker_cycle_requires_live_session_and_explicit_supervisor(self):
        class FakeSupervisor:
            def __init__(self):
                self.calls = 0

            def run_cycle(self):
                self.calls += 1
                return "bounded-cycle"

        supervisor = FakeSupervisor()
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions,
            worker_supervisor=supervisor,
        )
        self.assertEqual(controller.run_worker_cycle(), "bounded-cycle")
        self.assertEqual(supervisor.calls, 1)
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            controller.run_worker_cycle()
        self.assertEqual(supervisor.calls, 1)

    def test_worker_cycle_requires_workflow_approval_permission(self):
        class FakeSupervisor:
            def __init__(self):
                self.calls = 0

            def run_cycle(self):
                self.calls += 1
                return "should-not-run"

        restricted_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: (
                actor == self.identity.actor_id and action == "task:list"
            ),
        )
        restricted_app = CompanionApplicationService(
            self.provider, memory=self.memory, task_runtime=restricted_runtime,
        )
        supervisor = FakeSupervisor()
        controller = DesktopCompanionController(
            restricted_app, self.identity, self.sessions,
            worker_supervisor=supervisor,
        )
        with self.assertRaises(PermissionError):
            controller.run_worker_cycle()
        self.assertEqual(supervisor.calls, 0)

    def test_worker_cycle_fails_closed_when_not_composed(self):
        with self.assertRaisesRegex(RuntimeError, "not configured"):
            self.controller.run_worker_cycle()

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

    def test_desktop_brain_routes_clear_intent_to_catalog_specialist(self):
        self.provider.generate_chat = lambda *_args: (
            '{"tasks":[{"task_id":"market","description":"Estimate the market size",'
            '"required_capabilities":["research"],"depends_on":[]}]}'
        )
        plan = self.controller.propose_agent_plan("Estimate the market size")
        self.assertEqual(len(plan.subtasks), 1)
        self.assertEqual(plan.subtasks[0].agent_id, "yuki_market_research")
        self.assertEqual(plan.subtasks[0].required_capabilities, ("market_research",))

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
            # Profile identity is persisted alongside the user settings.
            self.assertEqual(created["file_count"], 2)
            result = self.controller.restore_backup(
                backup, restored, "a secure backup passphrase"
            )
        self.assertEqual(result["file_count"], 2)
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
        self.assertEqual(calls, ["memory", "conversation"])
        self.assertFalse(self.memory.context_enabled)

    def test_logout_clears_session_conversation_and_memory_context(self):
        self.controller.set_memory_context(True)
        self.controller.respond("hello")
        self.assertTrue(self.controller.logout())
        self.assertFalse(self.memory.context_enabled)
        self.assertEqual(self.app.session.conversation_turns, 0)
        with self.assertRaises(PermissionError):
            self.controller.respond("after logout")



    def test_backup_requires_explicit_account_memory_key_export(self):
        from core.profile_identity import account_memory_filename, load_or_create_profile_id
        from ui.desktop.backup import BackupError
        profile = Path(self.temp.name) / "account-profile"
        profile.mkdir()
        profile_id = load_or_create_profile_id(profile)
        (profile / account_memory_filename(profile_id, self.identity.actor_id)).write_text(
            "encrypted-placeholder", encoding="utf-8",
        )
        with patch("ui.desktop.controller.desktop_data_root", return_value=profile):
            with self.assertRaisesRegex(BackupError, "Explicitly enable encrypted memory-key export"):
                self.controller.create_backup(
                    Path(self.temp.name) / "account-profile.yukibak",
                    "a secure backup passphrase", include_memory_key=False,
                )

    def test_legacy_shared_memory_is_never_exported(self):
        from ui.desktop.backup import BackupError
        profile = Path(self.temp.name) / "legacy-profile"
        profile.mkdir()
        (profile / "memory.enc.json").write_text("legacy ciphertext", encoding="utf-8")
        with patch("ui.desktop.controller.desktop_data_root", return_value=profile):
            with self.assertRaisesRegex(BackupError, "Legacy profile-wide memory is quarantined"):
                self.controller.create_backup(
                    Path(self.temp.name) / "legacy-profile.yukibak",
                    "a secure backup passphrase",
                )

    def test_logout_invalidates_retained_memory_facade(self):
        self.controller.set_memory_context(True)
        self.assertTrue(self.controller.logout())
        with self.assertRaisesRegex(RuntimeError, "invalidated"):
            self.memory.list_memories()
        with self.assertRaisesRegex(RuntimeError, "invalidated"):
            self.memory.enable_context()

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



    def test_installed_skill_inventory_and_inspection_use_authenticated_owner(self):
        from types import SimpleNamespace
        workspace = Path(self.temp.name) / "workspace"
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions, workspace_path=workspace,
        )
        expected_root = workspace / "external_skills" / "desktop-installed" / hashlib.sha256(b"yuki-desktop-installed-skills:v1\0" + self.identity.actor_id.encode("utf-8")).hexdigest()
        record = SimpleNamespace(install_id="a" * 64, repository="owner/repo")
        with patch("core.installed_skill_registry.list_installed_skills", return_value=(record,)) as listing:
            self.assertEqual(controller.list_installed_skills(), (record,))
        listing.assert_called_once_with(expected_root, owner_id=self.identity.actor_id)
        with patch("core.installed_skill_registry.get_installed_skill", return_value=record) as inspect:
            self.assertIs(controller.inspect_installed_skill("a" * 64), record)
        inspect.assert_called_once_with(
            expected_root, owner_id=self.identity.actor_id, install_id="a" * 64,
        )

    def test_installed_skill_removal_requires_confirmation_and_live_owner(self):
        from types import SimpleNamespace
        workspace = Path(self.temp.name) / "workspace"
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions, workspace_path=workspace,
        )
        with patch("core.installed_skill_registry.uninstall_skill") as uninstall:
            with self.assertRaisesRegex(PermissionError, "confirmation_required"):
                controller.remove_installed_skill("a" * 64)
            uninstall.assert_not_called()
            record = SimpleNamespace(install_id="a" * 64)
            uninstall.return_value = record
            self.assertIs(
                controller.remove_installed_skill("a" * 64, confirmed=True), record,
            )
        uninstall.assert_called_once_with(
            workspace / "external_skills" / "desktop-installed" / hashlib.sha256(b"yuki-desktop-installed-skills:v1\0" + self.identity.actor_id.encode("utf-8")).hexdigest(),
            owner_id=self.identity.actor_id, install_id="a" * 64, confirmed=True,
        )

    def test_remote_skill_preview_requires_live_session_and_only_returns_verified_tree(self):
        workspace = Path(self.temp.name) / "workspace"
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions, workspace_path=workspace,
        )
        preview = object()
        verified = object()
        with patch("core.github_skill_source.GitHubSkillSource.acquire", return_value=(preview, verified)) as acquire:
            result = controller.preview_remote_skill(
                "example/skills", "a" * 40, "skills/research",
            )
        self.assertEqual(result, (preview, verified))
        acquire.assert_called_once_with(
            "example/skills", "a" * 40, "skills/research",
        )
        self.auth.revoke_session(self.identity.session_id)
        with patch("core.github_skill_source.GitHubSkillSource.acquire") as acquire:
            with self.assertRaises(PermissionError):
                controller.preview_remote_skill(
                    "example/skills", "a" * 40, "skills/research",
                )
            acquire.assert_not_called()

    def test_installed_skill_update_requires_confirmation_and_durable_store(self):
        workspace = Path(self.temp.name) / "workspace"
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions, workspace_path=workspace,
        )
        with patch("core.verified_skill_installer.install_verified_skill") as install:
            with self.assertRaisesRegex(PermissionError, "trusted_desktop_skill_approval_unavailable"):
                controller.approve_installed_skill_update(object(), confirmed=True)
            with self.assertRaisesRegex(PermissionError, "explicit_desktop_skill_update_confirmation_required"):
                controller.approve_installed_skill_update(object())
            with self.assertRaisesRegex(PermissionError, "trusted_desktop_skill_approval_unavailable"):
                controller.update_installed_skill(object(), approval_token="token", confirmed=True)
            install.assert_not_called()

    def test_installed_skill_update_consumes_owner_tree_bound_durable_approval(self):
        workspace = Path(self.temp.name) / "workspace"
        approval_store = LocalSkillInstallApprovalStore(
            Path(self.temp.name) / "desktop-skill-approvals.sqlite3"
        )
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions,
            workspace_path=workspace,
            skill_install_approval_store=approval_store,
        )
        import hashlib
        from core.skill_resource_preview import SkillResource, SkillTreePreview
        from core.skill_resource_verification import verify_skill_tree_blobs
        manifest = b"---\nname: desktop-test\ndescription: Desktop approval test\n---\nData only.\n"
        def blob_sha(content):
            return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
        preview = SkillTreePreview(
            repository="example/skills", commit="a" * 40,
            skill_path="skills/desktop-test",
            resources=(SkillResource("SKILL.md", blob_sha(manifest), len(manifest), "md"),),
            unsupported=(), total_bytes=len(manifest), tree_complete=True,
        )
        tree = verify_skill_tree_blobs(preview, {"SKILL.md": manifest})
        token = controller.approve_installed_skill_update(tree, confirmed=True)
        result = controller.update_installed_skill(
            tree, approval_token=token, confirmed=True,
        )
        self.assertTrue((result.directory / "SKILL.md").is_file())
        self.assertEqual(
            [event["action"] for event in approval_store.audit_events(owner_id=self.identity.actor_id)],
            ["issued", "consumed"],
        )
        with self.assertRaises(PermissionError):
            controller.update_installed_skill(
                tree, approval_token=token, confirmed=True,
            )

    def test_installed_skill_update_rejects_expired_desktop_session(self):
        workspace = Path(self.temp.name) / "workspace"
        approval_store = LocalSkillInstallApprovalStore(
            Path(self.temp.name) / "desktop-skill-approvals.sqlite3"
        )
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions,
            workspace_path=workspace, skill_install_approval_store=approval_store,
        )
        self.auth.revoke_session(self.identity.session_id)
        with self.assertRaises(PermissionError):
            controller.approve_installed_skill_update(object(), confirmed=True)

    def test_installed_skill_management_fails_after_session_expiry(self):
        workspace = Path(self.temp.name) / "workspace"
        controller = DesktopCompanionController(
            self.app, self.identity, self.sessions, workspace_path=workspace,
        )
        self.auth.revoke_session(self.identity.session_id)
        with patch("core.installed_skill_registry.list_installed_skills") as listing:
            with self.assertRaises(PermissionError):
                controller.list_installed_skills()
            listing.assert_not_called()


if __name__ == "__main__":
    unittest.main()
