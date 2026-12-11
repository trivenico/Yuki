import json
import unittest

from providers.semantic_verifier import IndependentSemanticVerifier


class FakeProvider:
    def __init__(self, model, text):
        self.model = model
        self.base_url = "https://example.test/v1"
        self.text = text
        self.calls = []

    def generate_chat(self, *, messages, tools, tool_choice):
        self.calls.append((messages, tools, tool_choice))
        return {"text": self.text, "tool_calls": {"tool_calls": []}}


class IndependentSemanticVerifierTests(unittest.TestCase):
    def test_uses_distinct_model_and_returns_structured_report(self):
        report = {
            "schema_version": 1,
            "coverage_complete": True,
            "omitted_claims": [],
            "claims": [{
                "claim": "There are 3 replicas.",
                "verdict": "supported",
                "evidence_refs": [0],
            }],
        }
        answer_provider = FakeProvider("answer-model", "")
        verifier_provider = FakeProvider("verify-model", json.dumps(report))
        verifier = IndependentSemanticVerifier(
            verifier_provider, answer_provider=answer_provider,
        )
        result = verifier(
            "There are 3 replicas.",
            [{"source": "docs", "claim_key": "replicas", "claim_value": "3"}],
        )
        self.assertEqual(result, report)
        self.assertEqual(verifier_provider.calls[0][1:], ([], "none"))
        self.assertEqual(answer_provider.calls, [])
        self.assertEqual(verifier.identity[1], "verify-model")

    def test_rejects_same_provider_model_identity(self):
        answer = FakeProvider("same-model", "")
        verifier = FakeProvider("same-model", "{}")
        with self.assertRaisesRegex(ValueError, "distinct"):
            IndependentSemanticVerifier(verifier, answer_provider=answer)

    def test_rejects_invalid_json(self):
        answer = FakeProvider("answer-model", "")
        verifier_provider = FakeProvider("verify-model", "not-json")
        verifier = IndependentSemanticVerifier(
            verifier_provider, answer_provider=answer,
        )
        with self.assertRaisesRegex(ValueError, "JSON"):
            verifier("A factual answer.", [{"source": "docs"}])

    def test_rejects_tool_proposals(self):
        class ToolProvider(FakeProvider):
            def generate_chat(self, *, messages, tools, tool_choice):
                return {
                    "text": "{}",
                    "tool_calls": {"tool_calls": [{"name": "do_something"}]},
                }
        answer = FakeProvider("answer-model", "")
        verifier = IndependentSemanticVerifier(
            ToolProvider("verify-model", "{}"), answer_provider=answer,
        )
        with self.assertRaisesRegex(ValueError, "must not request tools"):
            verifier("A factual answer.", [{"source": "docs"}])

    def test_rejects_oversized_or_empty_evidence(self):
        answer = FakeProvider("answer-model", "")
        verifier = IndependentSemanticVerifier(
            FakeProvider("verify-model", "{}"), answer_provider=answer,
        )
        with self.assertRaisesRegex(ValueError, "evidence"):
            verifier("A factual answer.", [])


if __name__ == "__main__":
    unittest.main()


    def test_close_is_idempotent_and_rejects_later_verification(self):
        class ClosableProvider(FakeProvider):
            def __init__(self, model, text):
                super().__init__(model, text)
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        answer = FakeProvider("answer-model", "")
        verifier_provider = ClosableProvider("verify-model", "{}")
        verifier = IndependentSemanticVerifier(
            verifier_provider, answer_provider=answer,
        )
        verifier.close()
        verifier.close()
        self.assertEqual(verifier_provider.close_calls, 1)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            verifier("A factual answer.", [{"source": "docs"}])


    def test_shutdown_waits_for_inflight_verification(self):
        import threading

        entered = threading.Event()
        release = threading.Event()
        close_started = threading.Event()
        close_finished = threading.Event()

        class BlockingProvider(FakeProvider):
            def generate_chat(self, *, messages, tools, tool_choice):
                entered.set()
                if not release.wait(2):
                    raise TimeoutError("test provider was not released")
                return {"text": "{}", "tool_calls": {"tool_calls": []}}

            def close(self):
                close_finished.set()

        answer = FakeProvider("answer-model", "")
        provider = BlockingProvider("verify-model", "{}")
        verifier = IndependentSemanticVerifier(provider, answer_provider=answer)
        verify_thread = threading.Thread(
            target=lambda: verifier("A factual answer.", [{"source": "docs"}]),
        )
        verify_thread.start()
        self.assertTrue(entered.wait(1))

        def close_verifier():
            close_started.set()
            verifier.close()

        close_thread = threading.Thread(target=close_verifier)
        close_thread.start()
        self.assertTrue(close_started.wait(1))
        self.assertFalse(close_finished.is_set())
        release.set()
        verify_thread.join(2)
        close_thread.join(2)
        self.assertFalse(verify_thread.is_alive())
        self.assertFalse(close_thread.is_alive())
        self.assertTrue(close_finished.is_set())
