import unittest

from core.resilience import HealthReport, HealthResult
from core.root_cause_intelligence import RootCauseIntelligence


class RootCauseIntelligenceTests(unittest.TestCase):
    def report(self, states):
        checks = tuple(
            HealthResult(name, status, "sanitized", 1)
            for name, status in states.items()
        )
        overall = "unhealthy" if any(item.status != "healthy" for item in checks) else "healthy"
        return HealthReport(overall, "2026-12-07T00:00:00+00:00", checks)

    def test_shared_failed_dependency_is_high_confidence_candidate(self):
        report = self.report({
            "database": "error",
            "api": "unhealthy",
            "worker": "unhealthy",
            "cache": "healthy",
        })
        results = {
            item.dependency: item
            for item in RootCauseIntelligence.analyze(report, {
                "database": ["api", "worker"],
                "cache": ["api", "worker"],
            })
        }
        result = results["database"]
        self.assertEqual(result.affected_checks, ("api", "worker"))
        self.assertEqual(result.confidence, "high")
        self.assertEqual(results["cache"].confidence, "low")

    def test_unmonitored_shared_dependency_is_candidate_not_fact(self):
        result, = RootCauseIntelligence.analyze(
            self.report({"api": "unhealthy", "worker": "error"}),
            {"message_bus": ["api", "worker"]},
        )
        self.assertEqual(result.confidence, "medium")
        self.assertEqual(result.dependency_check_status, "not_monitored")

    def test_single_dependent_does_not_produce_root_cause_candidate(self):
        result = RootCauseIntelligence.analyze(
            self.report({"api": "unhealthy", "worker": "healthy"}),
            {"database": ["api", "worker"]},
        )
        self.assertEqual(result, ())

    def test_healthy_dependency_is_low_confidence_and_graph_is_explicit(self):
        result, = RootCauseIntelligence.analyze(
            self.report({"database": "healthy", "api": "unhealthy", "worker": "unhealthy"}),
            {"database": ["api", "worker"]},
        )
        self.assertEqual(result.confidence, "low")

    def test_rejects_malformed_dependency_graph_entries(self):
        report = self.report({"api": "unhealthy", "worker": "unhealthy"})
        invalid_graphs = [
            {"database": "api"},
            {"database": ["api", ""]},
            {"database": ["api", 42]},
            {"": ["api", "worker"]},
        ]
        for graph in invalid_graphs:
            with self.subTest(graph=graph), self.assertRaises((TypeError, ValueError)):
                RootCauseIntelligence.analyze(report, graph)

    def test_rejects_oversized_dependency_graph(self):
        report = self.report({})
        graph = {f"dependency-{index}": [] for index in range(501)}
        with self.assertRaises(ValueError):
            RootCauseIntelligence.analyze(report, graph)

    def test_rejects_invalid_inputs(self):
        with self.assertRaises(TypeError):
            RootCauseIntelligence.analyze({}, {})
        with self.assertRaises(TypeError):
            RootCauseIntelligence.analyze(self.report({}), [])


if __name__ == "__main__":
    unittest.main()
