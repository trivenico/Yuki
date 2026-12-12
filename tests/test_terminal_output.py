import unittest

from core.terminal_output import sanitize_terminal_text


class TerminalOutputTests(unittest.TestCase):
    def test_removes_csi_and_preserves_plain_text_layout(self):
        value = "before\\x1b[2J\\x1b[31mred\\x1b[0m\nnext\tcolumn"
        self.assertEqual(
            sanitize_terminal_text(value),
            "before red\nnext\tcolumn",
        )

    def test_removes_osc_hyperlink_and_clipboard_sequences(self):
        value = (
            "safe "
            "\\x1b]8;;https://attacker.invalid\\x1b\\click me"
            "\\x1b]8;;\\x1b\\ "
            "\\x1b]52;c;ZXZpbA==\\x07"
            "tail"
        )
        cleaned = sanitize_terminal_text(value)
        self.assertNotIn("\\x1b", cleaned)
        self.assertNotIn("attacker.invalid", cleaned)
        self.assertNotIn("ZXZpbA==", cleaned)
        self.assertIn("safe click me", cleaned)
        self.assertTrue(cleaned.endswith("tail"))

    def test_removes_dcs_and_c0_c1_controls(self):
        value = "a\\x1bPpayload\\x1b\\b\\x00c\\x9bd"
        self.assertEqual(sanitize_terminal_text(value), "abcd")

    def test_rejects_non_text_values(self):
        with self.assertRaises(TypeError):
            sanitize_terminal_text({"answer": "text"})


if __name__ == "__main__":
    unittest.main()
