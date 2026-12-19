import unittest

from automation.workflow_store import _bounded_json


class WorkflowStoreStrictJsonTests(unittest.TestCase):
    def test_accepts_canonical_json_and_preserves_sorted_keys(self):
        self.assertEqual(
            _bounded_json({"z": 1, "a": [True, None, 2.5]}, 1024, "result"),
            '{"a":[true,null,2.5],"z":1}',
        )

    def test_rejects_non_finite_numbers_and_out_of_range_integers(self):
        for value in (float("nan"), float("inf"), float("-inf"), 2**80):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _bounded_json({"value": value}, 1024, "result")

    def test_rejects_custom_types_tuples_and_non_string_keys(self):
        for value in (object(), {"items": (1, 2)}, {1: "value"}):
            with self.subTest(value=type(value).__name__), self.assertRaises(ValueError):
                _bounded_json(value, 1024, "result")

    def test_rejects_cycles_and_invalid_unicode(self):
        cycle = []
        cycle.append(cycle)
        with self.assertRaisesRegex(ValueError, "strict bounded JSON"):
            _bounded_json(cycle, 1024, "result")
        with self.assertRaisesRegex(ValueError, "strict bounded JSON"):
            _bounded_json(chr(0xD800), 1024, "result")

    def test_enforces_encoded_size_limit(self):
        with self.assertRaisesRegex(ValueError, "byte limit"):
            _bounded_json({"value": "x" * 100}, 32, "result")


if __name__ == "__main__":
    unittest.main()
