import tempfile
import unittest
from pathlib import Path

from core.mcp_provider_receipt_store import MCPProviderReceiptConflict, SQLiteMCPProviderReceiptStore

class SQLiteMCPProviderReceiptStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SQLiteMCPProviderReceiptStore(str(Path(self.tmp.name) / "receipts.sqlite3"))
        self.identity = dict(owner_id="owner", provider_id="provider", account_id="account",
                             execution_id="a" * 64, call_id="call_1")

    def test_receipt_is_durably_retrievable_by_exact_execution(self):
        digest = self.store.store(**self.identity, receipt="signed-envelope")
        self.assertEqual(len(digest), 64)
        self.assertEqual(self.store.get_for_execution(
            owner_id="owner", execution_id="a" * 64, call_id="call_1",
        ), "signed-envelope")

    def test_receipt_survives_store_reconstruction(self):
        self.store.store(**self.identity, receipt="signed-envelope")
        reopened = SQLiteMCPProviderReceiptStore(str(Path(self.tmp.name) / "receipts.sqlite3"))
        self.assertEqual(reopened.get_for_execution(
            owner_id="owner", execution_id="a" * 64, call_id="call_1",
        ), "signed-envelope")

    def test_same_execution_cannot_replace_receipt_with_different_evidence(self):
        self.store.store(**self.identity, receipt="signed-envelope")
        with self.assertRaises(MCPProviderReceiptConflict):
            self.store.store(**self.identity, receipt="different-envelope")

    def test_receipt_lookup_is_owner_isolated(self):
        self.store.store(**self.identity, receipt="signed-envelope")
        self.assertIsNone(self.store.get_for_execution(
            owner_id="another-owner", execution_id="a" * 64, call_id="call_1",
        ))

    def test_replay_claim_is_atomic_and_only_first_claim_succeeds(self):
        self.assertTrue(self.store.claim_replay("provider", "account", "receipt-1", "a" * 64, "call_1"))
        self.assertTrue(self.store.claim_replay("provider", "account", "receipt-1", "a" * 64, "call_1"))
        self.assertFalse(self.store.claim_replay("provider", "account", "receipt-1", "b" * 64, "call_2"))

    def test_replay_claims_are_scoped_by_provider_account(self):
        self.assertTrue(self.store.claim_replay("provider", "account-a", "receipt-1", "a" * 64, "call_1"))
        self.assertTrue(self.store.claim_replay("provider", "account-b", "receipt-1", "b" * 64, "call_2"))

if __name__ == "__main__":
    unittest.main()