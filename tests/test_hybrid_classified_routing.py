import unittest

from providers.hybrid import HybridProvider


class FakeProvider:
    def __init__(self, name, available=True):
        self.name = name
        self.available = available
        self.calls = []

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.calls.append(prompt)
        return f"{self.name}:{prompt}"


class HybridClassifiedRoutingTests(unittest.TestCase):
    def setUp(self):
        self.local = FakeProvider("local")
        self.cloud = FakeProvider("cloud")
        self.provider = HybridProvider(
            self.local, self.cloud, cloud_tasks=["summarize"]
        )

    def test_public_allowlisted_task_needs_explicit_consent(self):
        result = self.provider.generate_classified(
            "summarize", "hello", data_classification="public",
            cloud_consent=True,
        )
        self.assertEqual(result, "cloud:hello")
        self.assertEqual(self.local.calls, [])
        self.assertEqual(self.cloud.calls, ["hello"])

    def test_confidential_data_never_routes_to_cloud(self):
        result = self.provider.generate_classified(
            "summarize", "secret", data_classification="confidential",
            cloud_consent=True,
        )
        self.assertEqual(result, "local:secret")
        self.assertEqual(self.cloud.calls, [])

    def test_unclassified_data_defaults_to_local(self):
        result = self.provider.generate_classified(
            "summarize", "unknown", data_classification="unspecified",
            cloud_consent=True,
        )
        self.assertEqual(result, "local:unknown")
        self.assertEqual(self.cloud.calls, [])

    def test_non_allowlisted_task_stays_local(self):
        result = self.provider.generate_classified(
            "research", "hello", data_classification="public",
            cloud_consent=True,
        )
        self.assertEqual(result, "local:hello")

    def test_private_task_fails_closed_when_local_unavailable(self):
        self.local.available = False
        with self.assertRaisesRegex(RuntimeError, "No provider is authorized"):
            self.provider.generate_classified(
                "summarize", "private", data_classification="confidential",
                cloud_consent=True,
            )
        self.assertEqual(self.cloud.calls, [])

    def test_cloud_unavailable_uses_local_for_public_task(self):
        self.cloud.available = False
        result = self.provider.generate_classified(
            "summarize", "hello", data_classification="public",
            cloud_consent=True,
        )
        self.assertEqual(result, "local:hello")

    def test_text_capability_is_required_by_default(self):
        with self.assertRaisesRegex(RuntimeError, "No provider is authorized"):
            self.provider.generate_classified(
                "summarize", "hello", data_classification="confidential",
                local_capabilities=[],
            )
        self.assertEqual(self.local.calls, [])
        self.assertEqual(self.cloud.calls, [])

    def test_capability_mismatch_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "No provider is authorized"):
            self.provider.generate_classified(
                "summarize", "image", data_classification="confidential",
                required_capabilities=["vision"],
                local_capabilities=["text"],
            )


if __name__ == "__main__":
    unittest.main()
