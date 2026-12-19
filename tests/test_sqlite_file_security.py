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
from core.sqlite_file_security import (
    SQLitePathSecurityError,
    prepare_private_sqlite_path,
)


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

    def test_macos_var_alias_normalizes_only_the_known_system_link(self):
        from core.portable_paths import _normalize_known_system_alias

        requested = Path("/var/folders/example/private.sqlite3")
        with patch("core.portable_paths.sys.platform", "darwin"), patch(
            "core.portable_paths.os.path.islink", return_value=True
        ), patch(
            "core.portable_paths.os.path.realpath", return_value="/private/var"
        ):
            normalized = _normalize_known_system_alias(requested)
        self.assertEqual(
            normalized, Path("/private/var/folders/example/private.sqlite3")
        )

    def test_macos_var_alias_does_not_normalize_unrelated_symlinks(self):
        from core.portable_paths import _normalize_known_system_alias

        requested = Path("/tmp/linked/private.sqlite3")
        with patch("core.portable_paths.sys.platform", "darwin"), patch(
            "core.portable_paths.os.path.islink", return_value=True
        ), patch(
            "core.portable_paths.os.path.realpath", return_value="/private/var"
        ):
            normalized = _normalize_known_system_alias(requested)
        self.assertEqual(normalized, requested)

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

    def test_directory_is_rejected_as_database_file(self):
        directory = self.root / "database.sqlite3"
        directory.mkdir()
        with self.assertRaises(SQLitePathSecurityError):
            prepare_private_sqlite_path(directory)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_auth_database_is_owner_only(self):
        path = self.root / "auth.sqlite3"
        path.write_bytes(b"")
        path.chmod(0o644)
        BuiltInAuthService(str(path))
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


    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_permissive_parent_is_rejected_without_changing_permissions(self):
        parent = self.root / "shared"
        parent.mkdir(mode=0o700)
        parent.chmod(0o755)
        with self.assertRaisesRegex(
            SQLitePathSecurityError, "database_parent_permissions_not_private"
        ):
            prepare_private_sqlite_path(parent / "private.sqlite3")
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o755)
        self.assertFalse((parent / "private.sqlite3").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX ownership semantics only")
    def test_foreign_owned_parent_is_rejected_before_database_creation(self):
        parent = self.root / "foreign"
        parent.mkdir(mode=0o700)
        with patch("core.sqlite_file_security.os.getuid", return_value=parent.stat().st_uid + 1):
            with self.assertRaisesRegex(
                SQLitePathSecurityError, "database_parent_must_be_owned_by_user"
            ):
                prepare_private_sqlite_path(parent / "private.sqlite3")
        self.assertFalse((parent / "private.sqlite3").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX symlink semantics")
    def test_parent_symlink_is_rejected(self):
        target = self.root / "real"
        target.mkdir(mode=0o700)
        alias = self.root / "alias"
        alias.symlink_to(target, target_is_directory=True)
        with self.assertRaises(SQLitePathSecurityError):
            prepare_private_sqlite_path(alias / "private.sqlite3")
        self.assertFalse((target / "private.sqlite3").exists())


    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_missing_database_parent_is_created_with_private_permissions(self):
        parent = self.root / "new-data" / "sqlite"
        path = Path(prepare_private_sqlite_path(parent / "state.sqlite3"))
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(parent.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
