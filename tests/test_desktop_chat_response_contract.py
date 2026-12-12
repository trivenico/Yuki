import unittest

from ui.desktop.launch import _respond_with_metadata


VALID = {
    "schema": "yuki.verification-provenance.v1",
    "citation_integrity": "passed",
    "independent_verifier": "unavailable",
    "semantic_entailment": "not_proven",
    "reason": "verifier_not_configured",
}


class DesktopChatResponseContractTests(unittest.TestCase):
    def test_requires_metadata_aware_controller(self):
        class LegacyController:
            def respond(self, message):
                return "unverified"

        with self.assertRaisesRegex(RuntimeError, "metadata-aware"):
            _respond_with_metadata(LegacyController(), "hello")

    def test_returns_only_completed_answer_and_versioned_provenance(self):
        class Controller:
            def respond_with_metadata(self, message):
                return {
                    "answer": "grounded response",
                    "verification": dict(VALID),
                    "status": "completed",
                    "replayed": True,
                    "unexpected_internal_field": "not forwarded",
                }

        result = _respond_with_metadata(Controller(), "hello")
        self.assertEqual(result["answer"], "grounded response")
        self.assertEqual(result["verification"], VALID)
        self.assertTrue(result["replayed"])
        self.assertNotIn("unexpected_internal_field", result)

    def test_rejects_noncompleted_or_malformed_provenance(self):
        cases = [
            {"answer": "text", "verification": dict(VALID), "status": "running"},
            {"answer": "text", "verification": {}, "status": "completed"},
            {
                "answer": "text",
                "verification": {**VALID, "semantic_entailment": "proven"},
                "status": "completed",
            },
            {
                "answer": "text",
                "verification": {**VALID, "extra": "field"},
                "status": "completed",
            },
            {"answer": " ", "verification": dict(VALID), "status": "completed"},
        ]
        for value in cases:
            with self.subTest(value=value):
                class Controller:
                    def respond_with_metadata(self, message):
                        return value

                with self.assertRaisesRegex(RuntimeError, "invalid verification provenance"):
                    _respond_with_metadata(Controller(), "hello")


if __name__ == "__main__":
    unittest.main()
