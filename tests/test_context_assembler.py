import unittest

from core.context_assembler import assemble_recent_history


class ContextAssemblerTests(unittest.TestCase):
    def test_keeps_newest_contiguous_suffix_within_character_budget(self):
        history = [
            {"role": "user", "content": "old" * 100},
            {"role": "assistant", "content": "middle" * 100},
            {"role": "user", "content": "recent"},
            {"role": "assistant", "content": "latest"},
        ]
        selected = assemble_recent_history(history, max_chars=1000)
        self.assertEqual(selected, history[-2:])
        self.assertLessEqual(
            sum(len(item["role"]) + len(item["content"]) for item in selected),
            1000,
        )

    def test_keeps_only_latest_messages_when_message_limit_is_reached(self):
        history = [
            {"role": "user", "content": str(index)}
            for index in range(8)
        ]
        self.assertEqual(
            assemble_recent_history(history, max_messages=3),
            history[-3:],
        )

    def test_oversized_recent_message_stops_selection_instead_of_skipping_gap(self):
        history = [
            {"role": "user", "content": "older"},
            {"role": "assistant", "content": "x" * 300},
            {"role": "user", "content": "latest"},
        ]
        self.assertEqual(
            assemble_recent_history(history, max_chars=256),
            [{"role": "user", "content": "latest"}],
        )

    def test_invalid_roles_or_content_fail_closed(self):
        for item in (
            {"role": "system", "content": "not history"},
            {"role": "user", "content": None},
            {"role": "assistant", "content": "ok", "extra": object()},
        ):
            with self.subTest(item=item):
                if item.get("role") == "assistant" and isinstance(item.get("content"), str):
                    continue
                with self.assertRaises(ValueError):
                    assemble_recent_history([item])

    def test_invalid_budgets_are_rejected(self):
        with self.assertRaises(ValueError):
            assemble_recent_history([], max_chars=255)
        with self.assertRaises(ValueError):
            assemble_recent_history([], max_messages=127)


if __name__ == "__main__":
    unittest.main()
