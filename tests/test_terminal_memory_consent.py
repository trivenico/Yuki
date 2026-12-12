import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryConsentStore
from integrated_terminal import _planning_memory_context


class TerminalMemoryConsentTests(unittest.TestCase):
    def test_planning_does_not_search_when_consent_is_disabled(self):
        class Search:
            calls = 0

            def search(self, *_args, **_kwargs):
                self.calls += 1
                return [{"text": "private note"}]

        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            search = Search()
            result = _planning_memory_context(search, consent, "local-terminal", "plan")

        self.assertEqual(result, [])
        self.assertEqual(search.calls, 0)

    def test_planning_fails_closed_when_consent_state_is_corrupt(self):
        class Search:
            calls = 0

            def search(self, *_args, **_kwargs):
                self.calls += 1
                return [{"text": "private note"}]

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "consent.json"
            path.write_text("{corrupt", encoding="utf-8")
            consent = MemoryConsentStore(path)
            search = Search()
            result = _planning_memory_context(search, consent, "local-terminal", "plan")

        self.assertEqual(result, [])
        self.assertEqual(search.calls, 0)

    def test_planning_searches_only_after_explicit_consent(self):
        class Search:
            calls = 0

            def search(self, query, *, limit):
                self.calls += 1
                self.assert_query = (query, limit)
                return [{"text": "approved note"}]

        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            consent.set_enabled("local-terminal", True)
            search = Search()
            result = _planning_memory_context(search, consent, "local-terminal", "goal")

        self.assertEqual(result, ["approved note"])
        self.assertEqual(search.calls, 1)
        self.assertEqual(search.assert_query, ("goal", 5))

    def test_consent_is_persisted_and_disable_is_effective(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "consent.json"
            first = MemoryConsentStore(path)
            first.set_enabled("local-terminal", True)
            self.assertTrue(MemoryConsentStore(path).is_enabled("local-terminal"))
            first.set_enabled("local-terminal", False)
            self.assertFalse(MemoryConsentStore(path).is_enabled("local-terminal"))


if __name__ == "__main__":
    unittest.main()
