import unittest

from providers.routing_policy import decide_provider_route


class ProviderRoutingPolicyTests(unittest.TestCase):
    def base(self, **overrides):
        values = {
            "task": "summarize",
            "data_classification": "public",
            "cloud_task_allowlist": ["summarize"],
            "cloud_consent": True,
            "local_available": True,
            "cloud_available": True,
            "required_capabilities": ["text"],
            "local_capabilities": ["text", "json"],
            "cloud_capabilities": ["text", "json"],
        }
        values.update(overrides)
        return decide_provider_route(**values)

    def test_explicitly_consented_public_task_can_use_cloud(self):
        decision = self.base()
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.provider, "cloud")

    def test_private_or_unclassified_data_stays_local(self):
        for classification in ("internal", "confidential", "restricted", "unspecified"):
            with self.subTest(classification=classification):
                decision = self.base(data_classification=classification)
                self.assertTrue(decision.allowed)
                self.assertEqual(decision.provider, "local")

    def test_missing_cloud_consent_keeps_task_local(self):
        decision = self.base(cloud_consent=False)
        self.assertEqual(decision.provider, "local")

    def test_task_must_be_allowlisted(self):
        decision = self.base(task="private_search")
        self.assertEqual(decision.provider, "local")

    def test_no_implicit_cloud_fallback(self):
        decision = self.base(
            data_classification="confidential",
            local_available=False,
            cloud_available=True,
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.provider, "none")

    def test_cloud_capability_must_cover_request(self):
        decision = self.base(
            local_available=False,
            required_capabilities=["text", "vision"],
            cloud_capabilities=["text"],
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.provider, "none")

    def test_authorized_public_task_can_use_cloud_if_local_unavailable(self):
        decision = self.base(local_available=False)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.provider, "cloud")

    def test_invalid_classification_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "data classification"):
            self.base(data_classification="top-secret")

    def test_string_allowlist_is_rejected_instead_of_iterated_character_by_character(self):
        with self.assertRaisesRegex(TypeError, "not a string"):
            self.base(cloud_task_allowlist="summarize")

    def test_string_capability_list_is_rejected(self):
        with self.assertRaisesRegex(TypeError, "not a string"):
            self.base(required_capabilities="text")

    def test_provider_availability_must_be_boolean(self):
        with self.assertRaisesRegex(TypeError, "availability"):
            self.base(local_available=1)

    def test_invalid_consent_is_rejected(self):
        with self.assertRaisesRegex(TypeError, "cloud_consent"):
            self.base(cloud_consent="yes")


if __name__ == "__main__":
    unittest.main()
