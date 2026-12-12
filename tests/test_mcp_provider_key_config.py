import base64
import unittest

from core.mcp_provider_key_config import build_provider_receipt_verifier
from core.mcp_provider_receipts import Ed25519MCPProviderReceiptVerifier


class ProviderReceiptKeyConfigTests(unittest.TestCase):
    def test_loads_raw_ed25519_public_key_from_secret_reference(self):
        raw = b"k" * 32
        verifier = build_provider_receipt_verifier(
            {("provider-a", "account-1"): "MCP_PROVIDER_A_ACCOUNT_1_RECEIPT_PUBLIC_KEY"},
            replay_guard=lambda *_: True,
            secret_resolver=lambda name: base64.b64encode(raw).decode("ascii"),
        )
        self.assertIsInstance(verifier, Ed25519MCPProviderReceiptVerifier)
        self.assertEqual(verifier._keys[("provider-a", "account-1")], raw)

    def test_rejects_missing_secret(self):
        with self.assertRaisesRegex(ValueError, "public_key_secret_missing"):
            build_provider_receipt_verifier(
                {("provider-a", "account-1"): "MCP_PROVIDER_A_RECEIPT_KEY"},
                replay_guard=lambda *_: True, secret_resolver=lambda _: None,
            )

    def test_rejects_noncanonical_reference_name(self):
        with self.assertRaisesRegex(ValueError, "key_reference_invalid"):
            build_provider_receipt_verifier(
                {("provider-a", "account-1"): "../private-key"},
                replay_guard=lambda *_: True, secret_resolver=lambda _: "x",
            )

    def test_rejects_wrong_key_length(self):
        with self.assertRaisesRegex(ValueError, "public_key_length_invalid"):
            build_provider_receipt_verifier(
                {("provider-a", "account-1"): "MCP_PROVIDER_A_RECEIPT_KEY"},
                replay_guard=lambda *_: True,
                secret_resolver=lambda _: base64.b64encode(b"short").decode("ascii"),
            )

    def test_rejects_reused_secret_reference(self):
        with self.assertRaisesRegex(ValueError, "key_reference_reused"):
            build_provider_receipt_verifier(
                {("provider-a", "account-1"): "MCP_RECEIPT_KEY",
                 ("provider-b", "account-2"): "MCP_RECEIPT_KEY"},
                replay_guard=lambda *_: True, secret_resolver=lambda _: base64.b64encode(b"k" * 32).decode("ascii"),
            )


if __name__ == "__main__":
    unittest.main()