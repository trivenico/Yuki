import unittest

from core.agent_results import validate_agent_result


class AgentResultValidationTests(unittest.TestCase):
    def test_accepts_and_detaches_strict_json_values(self):
        value = {"items": [1, True, None, "雪"], "score": 0.75}
        result = validate_agent_result(value)
        self.assertEqual(result, value)
        self.assertIsNot(result, value)
        self.assertIsNot(result["items"], value["items"])

    def test_rejects_non_finite_numbers_and_oversized_integers(self):
        for value in (float("nan"), float("inf"), float("-inf"), 2**80):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_agent_result({"value": value})

    def test_rejects_non_json_types_and_tuple_containers(self):
        for value in (object(), b"bytes", {"tuple": (1, 2)}, {"set": {1, 2}}):
            with self.subTest(value=type(value).__name__), self.assertRaises(ValueError):
                validate_agent_result(value)

    def test_rejects_cycles_and_invalid_unicode(self):
        cycle = []
        cycle.append(cycle)
        with self.assertRaisesRegex(ValueError, "circular"):
            validate_agent_result(cycle)
        with self.assertRaises(ValueError):
            validate_agent_result("\ud800")

    def test_rejects_excessive_depth_nodes_and_bytes(self):
        nested = "leaf"
        for _ in range(10):
            nested = [nested]
        with self.assertRaisesRegex(ValueError, "nested too deeply"):
            validate_agent_result(nested)
        with self.assertRaisesRegex(ValueError, "too many values"):
            validate_agent_result([None] * 1_001)
        with self.assertRaisesRegex(ValueError, "size limit"):
            validate_agent_result("x" * 65_537)

    def test_rejects_limits_outside_the_configured_ceiling(self):
        for kwargs in (
            {"max_bytes": 65_537},
            {"max_depth": 9},
            {"max_nodes": 1_001},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                validate_agent_result({"ok": True}, **kwargs)


if __name__ == "__main__":
    unittest.main()
