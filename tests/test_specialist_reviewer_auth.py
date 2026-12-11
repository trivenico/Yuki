"""Tests for the local specialist reviewer credential boundary."""
import unittest
from unittest.mock import patch

from main import _authenticate_specialist_reviewer


class SpecialistReviewerAuthenticationTests(unittest.TestCase):
    def test_reviewer_token_is_verified_without_echoing(self):
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_REVIEWER_ID": "independent-reviewer",
            "YUKI_SPECIALIST_REVIEWER_TOKEN": "r" * 40,
        }):
            with patch("main.getpass.getpass", return_value="r" * 40):
                self.assertEqual(
                    _authenticate_specialist_reviewer(), "independent-reviewer",
                )

    def test_invalid_reviewer_token_is_rejected(self):
        with patch.dict("os.environ", {
            "YUKI_SPECIALIST_REVIEWER_ID": "independent-reviewer",
            "YUKI_SPECIALIST_REVIEWER_TOKEN": "r" * 40,
        }):
            with patch("main.getpass.getpass", return_value="wrong-token"):
                with self.assertRaisesRegex(PermissionError, "authentication failed"):
                    _authenticate_specialist_reviewer()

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
