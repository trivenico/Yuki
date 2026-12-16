import unittest

from core.production_release_gate import build_production_release_gate


class ProductionReleaseGateTests(unittest.TestCase):
    def test_gate_is_blocked_and_all_requirements_start_unverified(self):
        report = build_production_release_gate()
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["production_ready"])
        self.assertFalse(report["evidence_accepted"])
        self.assertEqual(report["requirement_count"], 12)
        self.assertEqual(report["verified_count"], 0)
        self.assertEqual(
            report["blocking_requirement_ids"],
            [item["id"] for item in report["requirements"]],
        )
        self.assertTrue(all(item["status"] == "not_verified" for item in report["requirements"]))

    def test_gate_is_a_fresh_defensive_inventory(self):
        first = build_production_release_gate()
        first["requirements"][0]["status"] = "verified"
        first["requirements"].clear()
        second = build_production_release_gate()
        self.assertEqual(second["requirements"][0]["status"], "not_verified")
        self.assertEqual(second["requirement_count"], 12)


if __name__ == "__main__":
    unittest.main()
