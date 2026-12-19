import importlib.util
import tempfile
import unittest
from pathlib import Path

from core.account_backup_service import AccountBackupError, AccountBackupService
from core.account_erasure_ledger import AccountErasureLedger
from ui.desktop.backup import BackupError, create_encrypted_backup


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "cryptography optional extra is not installed")
class AccountBackupServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.ledger = AccountErasureLedger(root / "erasure.sqlite3")
        self.service = AccountBackupService(self.ledger)
        self.source = root / "source"
        self.source.mkdir()
        (self.source / "profile.json").write_text('{"account": "owner-a"}', encoding="utf-8")
        self.backup = root / "account.yukibak"
        self.passphrase = "a sufficiently long passphrase"

    def test_authenticated_owner_is_embedded_and_live_restore_succeeds(self):
        self.service.create_backup(
            self.source, self.backup, self.passphrase, owner_id="owner-a",
        )
        result = self.service.restore_backup(
            self.backup, Path(self.temp.name) / "restored",
            self.passphrase, owner_id="owner-a",
        )
        self.assertTrue((Path(result["destination"]) / ".yuki" / "profile.json").exists())

    def test_erasure_tombstone_blocks_restore_and_future_backup(self):
        self.service.create_backup(
            self.source, self.backup, self.passphrase, owner_id="owner-a",
        )
        self.ledger.create_request(
            owner_id="owner-a", idempotency_key="delete-1",
            actor_id="owner-a", policy_version="privacy-v1",
        )
        with self.assertRaisesRegex(BackupError, "account is erased"):
            self.service.restore_backup(
                self.backup, Path(self.temp.name) / "blocked",
                self.passphrase, owner_id="owner-a",
            )
        self.assertFalse((Path(self.temp.name) / "blocked").exists())
        with self.assertRaisesRegex(AccountBackupError, "tombstone"):
            self.service.create_backup(
                self.source, Path(self.temp.name) / "second.yukibak",
                self.passphrase, owner_id="owner-a",
            )

    def test_cross_owner_backup_restore_is_rejected(self):
        self.service.create_backup(
            self.source, self.backup, self.passphrase, owner_id="owner-a",
        )
        with self.assertRaisesRegex(BackupError, "account is erased"):
            self.service.restore_backup(
                self.backup, Path(self.temp.name) / "wrong-owner",
                self.passphrase, owner_id="owner-b",
            )
        self.assertFalse((Path(self.temp.name) / "wrong-owner").exists())

    def test_legacy_unscoped_backup_is_rejected_by_account_restore(self):
        legacy = Path(self.temp.name) / "legacy.yukibak"
        create_encrypted_backup(
            self.source, legacy, self.passphrase,
        )
        destination = Path(self.temp.name) / "legacy-restore"
        with self.assertRaisesRegex(
            BackupError, "Legacy unscoped backups cannot be restored"
        ):
            self.service.restore_backup(
                legacy, destination, self.passphrase, owner_id="owner-a",
            )
        self.assertFalse(destination.exists())

    def test_untrusted_tombstone_checker_override_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "owner_erasure_check_is_bound"):
            self.service.restore_backup(
                self.backup, Path(self.temp.name) / "restore",
                self.passphrase, owner_id="owner-a",
                owner_erasure_check=lambda owner: False,
            )


if __name__ == "__main__":
    unittest.main()
