import os
import stat
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from automation.workflow_store import WorkflowRunStore
from core.approval_audit import SQLiteApprovalAuditLog
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore
from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.mcp_tool_policy_store import SQLiteMCPToolPolicyStore
from core.oauth_credential_vault import SQLiteOAuthCredentialVault
from core.pending_approvals import SQLitePendingApprovalStore
from core.proactive_alerts import ProactiveAlertStore
from core.sqlite_file_security import (
    SQLitePathSecurityError,
    prepare_private_sqlite_path,
)
from core.approved_skill_wiring import SkillApprovalStore


class _TestCipher:
    def encrypt(self, plaintext, *, associated_data):
        return "test-key", plaintext

    def decrypt(self, key_id, ciphertext, *, associated_data):
        return ciphertext


class SQLiteFileSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_existing_permissive_parent_is_rejected_without_chmod(self):
        parent = self.root / "shared"
        parent.mkdir(mode=0o700)
        parent.chmod(0o755)
        with self.assertRaisesRegex(
            SQLitePathSecurityError, "database_parent_permissions_not_private"
        ):
            prepare_private_sqlite_path(parent / "private.sqlite3")
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o755)
        self.assertFalse((parent / "private.sqlite3").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_foreign_owned_parent_is_rejected_without_chmod(self):
        parent = self.root / "foreign"
        parent.mkdir(mode=0o700)
        parent.chmod(0o700)
        original_mode = stat.S_IMODE(parent.stat().st_mode)
        with patch(
            "core.sqlite_file_security.os.getuid",
            return_value=parent.stat().st_uid + 1,
        ):
            with self.assertRaisesRegex(
                SQLitePathSecurityError, "database_parent_must_be_owned_by_user"
            ):
                prepare_private_sqlite_path(parent / "private.sqlite3")
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), original_mode)
        self.assertFalse((parent / "private.sqlite3").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_private_parent_allows_database_and_sidecar_containment(self):
        parent = self.root / "private"
        parent.mkdir(mode=0o700)
        path = Path(prepare_private_sqlite_path(parent / "private.sqlite3"))
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_new_database_is_owner_only(self):
        path = Path(prepare_private_sqlite_path(self.root / "private.sqlite3"))
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_existing_permissive_database_is_tightened(self):
        path = self.root / "existing.sqlite3"
        path.write_bytes(b"")
        path.chmod(0o644)
        prepare_private_sqlite_path(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "O_NOFOLLOW is unavailable")
    def test_symbolic_link_is_rejected(self):
        target = self.root / "target.sqlite3"
        target.write_bytes(b"do not modify")
        link = self.root / "linked.sqlite3"
        link.symlink_to(target)
        with self.assertRaises(SQLitePathSecurityError):
            prepare_private_sqlite_path(link)
        self.assertEqual(target.read_bytes(), b"do not modify")

    @unittest.skipUnless(os.name == "posix", "POSIX hard-link semantics only")
    def test_hard_link_is_rejected(self):
        target = self.root / "target.sqlite3"
        target.write_bytes(b"do not modify")
        alias = self.root / "alias.sqlite3"
        os.link(target, alias)
        with self.assertRaises(SQLitePathSecurityError):
            prepare_private_sqlite_path(alias)

    @unittest.skipUnless(os.name == "nt", "Windows ACL behavior only")
    def test_windows_storage_fails_closed_until_guarded_sqlite_is_available(self):
        parent = self.root / "not-created" / "private"
        path = parent / "private.sqlite3"
        with self.assertRaisesRegex(
            SQLitePathSecurityError,
            "windows_acl_guarded_sqlite_unavailable",
        ):
            prepare_private_sqlite_path(path)
        # Fail closed before creating any part of the requested storage tree.
        self.assertFalse(parent.exists())
        self.assertFalse(path.exists())

    def test_directory_is_rejected_as_database_file(self):
        directory = self.root / "database.sqlite3"
        directory.mkdir()
        with self.assertRaises(SQLitePathSecurityError):
            prepare_private_sqlite_path(directory)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_skill_approval_store_database_is_owner_only(self):
        path = self.root / "skill-approvals.sqlite3"
        SkillApprovalStore(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_skill_approval_store_refuses_permissive_parent(self):
        parent = self.root / "shared-skill-state"
        parent.mkdir(mode=0o700)
        parent.chmod(0o755)
        with self.assertRaisesRegex(
            SQLitePathSecurityError, "database_parent_permissions_not_private"
        ):
            SkillApprovalStore(parent / "approvals.sqlite3")
        self.assertFalse((parent / "approvals.sqlite3").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_proactive_alert_store_refuses_permissive_parent(self):
        parent = self.root / "shared-alert-state"
        parent.mkdir(mode=0o700)
        parent.chmod(0o755)
        with self.assertRaisesRegex(
            SQLitePathSecurityError, "database_parent_permissions_not_private"
        ):
            ProactiveAlertStore(parent / "alerts.sqlite3")
        self.assertFalse((parent / "alerts.sqlite3").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_auth_database_is_owner_only(self):
        path = self.root / "auth.sqlite3"
        path.write_bytes(b"")
        path.chmod(0o644)
        BuiltInAuthService(str(path))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_auth_wal_and_shared_memory_files_are_owner_only(self):
        path = self.root / "auth-sidecars.sqlite3"
        auth = BuiltInAuthService(str(path), password_iterations=100_000)
        auth.create_account("sidecar.user", "A sufficiently long password 9!")
        # Keep a connection open so SQLite retains its WAL/SHM sidecars while
        # their permissions are inspected.
        with auth._connect() as db:
            db.execute(
                "UPDATE auth_users SET failed_logins=failed_logins WHERE username=?",
                ("sidecar.user",),
            )
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(path) + suffix)
                self.assertTrue(sidecar.exists(), f"expected SQLite sidecar: {suffix}")
                self.assertEqual(stat.S_IMODE(sidecar.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_device_and_inference_shared_database_is_owner_only(self):
        path = self.root / "devices.sqlite3"
        pairing = DevicePairingService(str(path))
        InferenceJobService(str(path), pairing)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_sensitive_store_databases_are_owner_only(self):
        constructors = (
            ("oauth.sqlite3", lambda p: SQLiteOAuthCredentialVault(
                str(p), cipher=_TestCipher(), hmac_key=b"k" * 32
            )),
            ("mcp.sqlite3", SQLiteMCPToolPolicyStore),
            ("workflow.sqlite3", WorkflowRunStore),
            ("approval-audit.sqlite3", SQLiteApprovalAuditLog),
            ("pending-approvals.sqlite3", SQLitePendingApprovalStore),
            ("income.sqlite3", SQLiteIncomeOpportunityStore),
            ("proactive-alerts.sqlite3", ProactiveAlertStore),
        )
        for filename, construct in constructors:
            with self.subTest(filename=filename):
                path = self.root / filename
                construct(str(path))
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_conversation_wal_and_shared_memory_files_are_owner_only(self):
        path = self.root / "conversations.sqlite3"
        store = ConversationStore(path)
        with store._connect() as db:
            db.execute(
                "INSERT INTO conversations "
                "(conversation_id, owner_id, title, created_at, updated_at, version, archived) "
                "VALUES ('conversation-00000001', 'owner', 'Private', 'now', 'now', 0, 0)"
            )
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(path) + suffix)
                if sidecar.exists():
                    self.assertEqual(stat.S_IMODE(sidecar.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_auth_database_and_wal_artifacts_are_gitignored(self):
        ignore_file = Path(__file__).resolve().parents[1] / ".gitignore"
        patterns = {
            line.strip()
            for line in ignore_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertIn("*.sqlite3", patterns)
        self.assertIn("*.sqlite3-wal", patterns)
        self.assertIn("*.sqlite3-shm", patterns)
        self.assertIn("*.sqlite3-journal", patterns)


    @unittest.skipUnless(os.name == "posix", "POSIX directory descriptor semantics only")
    def test_database_open_is_relative_to_pinned_parent_descriptor(self):
        real_open = os.open
        calls = []
        def recording_open(path, flags, *args, **kwargs):
            calls.append((path, kwargs.get("dir_fd")))
            return real_open(path, flags, *args, **kwargs)
        with patch("core.sqlite_file_security.os.open", side_effect=recording_open):
            path = Path(prepare_private_sqlite_path(self.root / "private" / "db.sqlite3"))
        self.assertTrue(path.is_file())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], self.root / "private")
        self.assertIsNone(calls[0][1])
        self.assertEqual(calls[1][0], "db.sqlite3")
        self.assertIsNotNone(calls[1][1])

    @unittest.skipUnless(os.name == "posix", "POSIX directory descriptor semantics only")
    def test_parent_descriptor_is_closed_when_database_open_fails(self):
        real_open, real_close = os.open, os.close
        parent_descriptors, calls = [], 0
        def failing_open(path, flags, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                fd = real_open(path, flags, *args, **kwargs)
                parent_descriptors.append(fd)
                return fd
            raise OSError("injected database open failure")
        with patch("core.sqlite_file_security.os.open", side_effect=failing_open), \
             patch("core.sqlite_file_security.os.close", wraps=real_close) as close_spy:
            with self.assertRaisesRegex(SQLitePathSecurityError, "database_path_cannot_be_secured"):
                prepare_private_sqlite_path(self.root / "private" / "db.sqlite3")
        self.assertEqual(len(parent_descriptors), 1)
        close_spy.assert_any_call(parent_descriptors[0])
        self.assertFalse((self.root / "private" / "db.sqlite3").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_shared_writable_parent_is_rejected_without_chmod(self):
        parent = self.root / "shared"
        parent.mkdir(mode=0o700)
        parent.chmod(0o777)
        with self.assertRaisesRegex(SQLitePathSecurityError, "database_parent_permissions_not_private"):
            prepare_private_sqlite_path(parent / "private.sqlite3")
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o777)
        self.assertFalse((parent / "private.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
