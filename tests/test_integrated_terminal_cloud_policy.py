import unittest

from integrated_terminal import _generate_public_cloud_request
from providers.hybrid import HybridProvider


class FakeProvider:
    def __init__(self, name):
        self.name = name
        self.calls = []
        self.available = True

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.calls.append(prompt)
        return f"{self.name}:{prompt}"


class InteractiveCloudPolicyTests(unittest.TestCase):
    def setUp(self):
        self.local = FakeProvider("local")
        self.cloud = FakeProvider("cloud")
        self.provider = HybridProvider(
            self.local, self.cloud, cloud_tasks=("summarize",)
        )

    def test_interactive_confirmation_alone_cannot_authorize_cloud_dispatch(self):
        approvals = []

        def confirm(action, reason, risk):
            approvals.append((action, reason, risk))
            return True

        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_unavailable"):
            _generate_public_cloud_request(
                self.provider, "summarize", "public release notes", confirm
            )

        self.assertEqual(self.cloud.calls, [])
        self.assertEqual(self.local.calls, [])
        self.assertIn("only public information", approvals[0][1])
        self.assertIn("no personal", approvals[0][1])

    def test_cancelled_request_sends_no_data(self):
        result = _generate_public_cloud_request(
            self.provider, "summarize", "do not send", lambda *_: False
        )

        self.assertIsNone(result)
        self.assertEqual(self.cloud.calls, [])
        self.assertEqual(self.local.calls, [])

    def test_non_allowlisted_task_is_rejected_before_confirmation(self):
        confirmations = []

        with self.assertRaises(ValueError):
            _generate_public_cloud_request(
                self.provider,
                "private-task",
                "private data",
                lambda *args: confirmations.append(args) or True,
            )

        self.assertEqual(confirmations, [])
        self.assertEqual(self.cloud.calls, [])

    def test_non_hybrid_provider_is_rejected(self):
        with self.assertRaises(TypeError):
            _generate_public_cloud_request(
                self.local, "summarize", "public", lambda *_: True
            )


if __name__ == "__main__":
    unittest.main()
