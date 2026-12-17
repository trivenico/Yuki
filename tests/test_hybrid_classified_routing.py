import unittest

from providers.hybrid import HybridProvider


class FakeProvider:
    def __init__(self, name, available=True):
        self.name = name
        self.available = available
        self.calls = []
        self.model = name + "-model"
        self.base_url = "https://" + name + ".example/v1"

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.calls.append(prompt)
        return f"{self.name}:{prompt}"


class HybridClassifiedRoutingTests(unittest.TestCase):
    def setUp(self):
        self.local = FakeProvider("local")
        self.cloud = FakeProvider("cloud")
        self.authorization_requests = []

        def trusted_authorizer(**request):
            self.authorization_requests.append(request)
            return True

        self.provider = HybridProvider(
            self.local, self.cloud, cloud_tasks=["summarize"],
            cloud_authorizer=trusted_authorizer,
        )

    def test_public_allowlisted_task_requires_trusted_request_bound_authorization(self):
        result = self.provider.generate_classified(
            "summarize", "hello", data_classification="public",
            cloud_consent=True,
        )
        self.assertEqual(result, "cloud:hello")
        self.assertEqual(self.local.calls, [])
        self.assertEqual(self.cloud.calls, ["hello"])
        request = self.authorization_requests[0]
        self.assertEqual(request["task"], "summarize")
        self.assertEqual(len(request["prompt_sha256"]), 64)
        self.assertIn("cloud.example", request["provider_identity"])
        self.assertEqual(request["data_classification"], "public")
        self.assertIs(request["cloud_consent"], True)

    def test_caller_supplied_public_and_consent_cannot_authorize_without_host_verifier(self):
        provider = HybridProvider(self.local, self.cloud, cloud_tasks=["summarize"])
        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_unavailable"):
            provider.generate_classified(
                "summarize", "hello", data_classification="public", cloud_consent=True,
            )
        self.assertEqual(self.cloud.calls, [])
        self.assertEqual(self.local.calls, [])

    def test_authorizer_denial_and_errors_never_send_to_cloud(self):
        denied = HybridProvider(
            self.local, self.cloud, cloud_tasks=["summarize"],
            cloud_authorizer=lambda **_: False,
        )
        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_denied"):
            denied.generate_classified(
                "summarize", "hello", data_classification="public", cloud_consent=True,
            )
        broken = HybridProvider(
            self.local, self.cloud, cloud_tasks=["summarize"],
            cloud_authorizer=lambda **_: (_ for _ in ()).throw(RuntimeError("offline")),
        )
        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_failed"):
            broken.generate_classified(
                "summarize", "hello", data_classification="public", cloud_consent=True,
            )
        self.assertEqual(self.cloud.calls, [])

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
