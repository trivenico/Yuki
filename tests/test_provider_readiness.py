import unittest

from providers.readiness import (
    describe_provider,
    probe_provider_availability,
    probe_and_record_provider_health,
)


class ProviderReadinessTests(unittest.TestCase):
    def test_description_is_metadata_only_and_reports_capabilities(self):
        class Provider:
            availability_scope = "api_key_present_only"

            def is_available(self):
                raise AssertionError("description must not probe")

            def generate(self, prompt):
                return "ok"

            def generate_chat(self, **kwargs):
                return {"text": "ok", "tool_calls": {"tool_calls": []}}

        report = describe_provider(Provider())
        self.assertEqual(report["provider"], "Provider")
        self.assertEqual(report["availability"], "not_checked")
        self.assertEqual(report["availability_scope"], "api_key_present_only")
        self.assertTrue(report["capabilities"]["text_generation"])
        self.assertTrue(report["capabilities"]["chat"])
        self.assertTrue(report["capabilities"]["tool_proposals"])
        self.assertFalse(report["capabilities"]["native_streaming"])
        self.assertFalse(report["capabilities"]["embeddings"])

    def test_probe_reports_only_boolean_availability_with_scope(self):
        class Provider:
            availability_scope = "executable_installed_only"

            def is_available(self):
                return True

        report = probe_provider_availability(Provider())
        self.assertEqual(report["availability"], "available")
        self.assertEqual(report["availability_scope"], "executable_installed_only")

    def test_probe_sanitizes_provider_exceptions(self):
        class Provider:
            def is_available(self):
                raise RuntimeError("secret-bearing diagnostic")

        report = probe_provider_availability(Provider())
        self.assertEqual(report["availability"], "probe_error")
        self.assertNotIn("secret-bearing", repr(report))

    def test_non_true_probe_result_is_unavailable(self):
        class Provider:
            def is_available(self):
                return 1

        self.assertEqual(
            probe_provider_availability(Provider())["availability"],
            "unavailable",
        )

    def test_probe_records_only_boolean_health_and_sanitizes_failure(self):
        class Provider:
            def is_available(self):
                raise RuntimeError("sensitive provider response")

        class Store:
            def __init__(self):
                self.records = []

            def record_probe(self, **kwargs):
                self.records.append(kwargs)

        store = Store()
        report = probe_and_record_provider_health(
            Provider(), provider_id="local-model", health_store=store
        )
        self.assertEqual(report["availability"], "probe_error")
        self.assertEqual(
            store.records,
            [{"provider_id": "local-model", "available": False}],
        )
        self.assertNotIn("sensitive provider response", repr(store.records))

    def test_probe_requires_health_store_contract(self):
        with self.assertRaisesRegex(TypeError, "record_probe"):
            probe_and_record_provider_health(
                object(), provider_id="local-model", health_store=object()
            )

    def test_missing_provider_is_rejected(self):
        with self.assertRaisesRegex(TypeError, "provider is required"):
            describe_provider(None)


if __name__ == "__main__":
    unittest.main()
