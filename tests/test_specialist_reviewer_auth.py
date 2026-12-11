"""Tests for the local specialist reviewer credential boundary."""
import unittest
from unittest.mock import patch

from main import _authenticate_specialist_reviewer, _configured_specialist_handler_roles


class SpecialistReviewerAuthenticationTests(unittest.TestCase):
    def test_reviewer_token_is_verified_without_echoing(self):
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_REVIEWER_ID": "independent-reviewer",
            "YUKI_SPECIALIST_REVIEWER_TOKEN": "r" * 40,
        }):
            with patch("main.getpass.getpass", return_value="r" * 40):
                self.assertEqual(
                    _authenticate_specialist_reviewer(), ("independent-reviewer", "r" * 40),
                )

    def test_invalid_reviewer_token_is_rejected(self):
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_REVIEWER_ID": "independent-reviewer",
            "YUKI_SPECIALIST_REVIEWER_TOKEN": "r" * 40,
        }):
            with patch("main.getpass.getpass", return_value="wrong-token"):
                with self.assertRaisesRegex(PermissionError, "authentication failed"):
                    _authenticate_specialist_reviewer()

    def test_host_binding_configuration_accepts_only_fixed_builtin_roles(self):
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_HANDLER_BINDINGS": '{"translator":"research","writer":"reporting"}',
        }):
            self.assertEqual(
                _configured_specialist_handler_roles(),
                {"translator": "research", "writer": "reporting"},
            )
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_HANDLER_BINDINGS": '{"shell":"execute"}',
        }):
            self.assertEqual(_configured_specialist_handler_roles(), {})

    def test_host_binding_configuration_rejects_oversized_or_non_object_values(self):
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_HANDLER_BINDINGS": "[" + (" " * 8_001) + "]",
        }):
            self.assertEqual(_configured_specialist_handler_roles(), {})
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_HANDLER_BINDINGS": '["research"]',
        }):
            self.assertEqual(_configured_specialist_handler_roles(), {})

    def test_host_binding_configuration_rejects_invalid_ids_and_duplicate_keys(self):
        for raw in (
            '{"bad id":"research"}',
            '{"translator":"research","translator":"coding"}',
        ):
            with self.subTest(raw=raw), patch.dict(
                "os.environ", {"YUKI_SPECIALIST_HANDLER_BINDINGS": raw},
            ):
                self.assertEqual(_configured_specialist_handler_roles(), {})

    def test_missing_or_short_reviewer_configuration_fails_closed(self):
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_REVIEWER_ID": "independent-reviewer",
            "YUKI_SPECIALIST_REVIEWER_TOKEN": "too-short",
        }):
            with patch("main.getpass.getpass") as prompt:
                with self.assertRaisesRegex(PermissionError, "32-character"):
                    _authenticate_specialist_reviewer()
                prompt.assert_not_called()


if __name__ == "__main__":
    unittest.main()
