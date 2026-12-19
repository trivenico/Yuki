import json
import tempfile
import unittest
from pathlib import Path

from skills.routing import SkillRouter


class SkillRouterTests(unittest.TestCase):
    def setUp(self):
        self.router = SkillRouter()

    def test_returns_deterministic_ranked_suggestions_without_execution(self):
        first = self.router.recommend("Please review this GitHub pull request and fix the code")
        second = self.router.recommend("Please review this GitHub pull request and fix the code")
        self.assertEqual(first, second)
        self.assertEqual(first[0]["route_id"], "github-workflow")
        self.assertIn("github_lifecycle", first[0]["skills"])

    def test_filters_unavailable_skills(self):
        results = self.router.recommend(
            "Research this topic on the web",
            available_skills={"knowledge"},
        )
        self.assertEqual(results[0]["skills"], ("knowledge",))

    def test_available_skill_names_must_be_a_valid_collection(self):
        for invalid in ("knowledge", b"knowledge", None):
            if invalid is None:
                continue
            with self.subTest(value=invalid):
                with self.assertRaises(ValueError):
                    self.router.recommend("Research this topic on the web", available_skills=invalid)
        for invalid in ([None], ["Bad Name"], ["x"]):
            with self.subTest(value=invalid):
                with self.assertRaises(ValueError):
                    self.router.recommend("Research this topic on the web", available_skills=invalid)

    def test_available_skill_names_are_bounded_before_materialization(self):
        values = (f"skill_{index}" for index in range(257))
        with self.assertRaisesRegex(ValueError, "available_skill_names_too_large"):
            self.router.recommend(
                "Research this topic on the web",
                available_skills=values,
            )

    def test_available_skill_iterator_failure_is_normalized(self):
        def broken():
            yield "knowledge"
            raise RuntimeError("private iterator failure")

        with self.assertRaisesRegex(ValueError, "available_skill_names_invalid"):
            self.router.recommend(
                "Research this topic on the web",
                available_skills=broken(),
            )

    def test_no_match_returns_empty(self):
        self.assertEqual(self.router.recommend("hello there"), ())

    def test_invalid_task_and_limit_are_rejected(self):
        for task in ("", " "):
            with self.assertRaises(ValueError):
                self.router.recommend(task)
        with self.assertRaises(ValueError):
            self.router.recommend("research", limit=0)
        with self.assertRaises(ValueError):
            self.router.recommend("x" * 4001)

    def test_duplicate_json_keys_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "routes.json"
            path.write_text(
                '{"schema_version":1,"schema_version":1,"routes":[]}',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "route_config_invalid"):
                SkillRouter(path)

    def test_unknown_or_malformed_schema_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "routes.json"
            path.write_text(json.dumps({"schema_version": 1, "routes": [
                {"id": "bad", "label": "Bad", "priority": True,
                 "keywords": ["x"], "skills": ["web_fetch"]}
            ]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "route_config_priority_invalid"):
                SkillRouter(path)


if __name__ == "__main__":
    unittest.main()
