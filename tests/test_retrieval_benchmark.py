import unittest
from dataclasses import replace
import tempfile
from pathlib import Path

from core.vector_memory import VectorMemory

from evaluation.retrieval_benchmark import (
    RetrievalEvaluationError, evaluate_retriever, evaluate_vector_memory,
    validate_retrieval_report,
)


class RetrievalBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.cases = [
            {"case_id": "case-a", "query": "where is the deployment guide",
             "relevant_ids": ["doc-deploy", "doc-runbook"]},
            {"case_id": "case-b", "query": "how to rotate a key",
             "relevant_ids": ["doc-security"]},
        ]

    def test_computes_recall_precision_mrr_ndcg_and_hit_rate(self):
        def search(query, *, limit):
            self.assertEqual(limit, 3)
            if "deployment" in query:
                return [{"id": "doc-other"}, {"id": "doc-deploy"}, {"id": "doc-runbook"}]
            return [{"id": "doc-security"}]

        report = evaluate_retriever(
            self.cases, search, benchmark_id="knowledge-core",
            retriever_id="lexical-v1", k=3,
            evaluated_at="2026-12-07T10:00:00+00:00",
        )
        self.assertEqual(report.case_count, 2)
        self.assertEqual(report.mean_recall_at_k, 1.0)
        self.assertEqual(report.mean_precision_at_k, 0.5)
        self.assertEqual(report.mean_reciprocal_rank, 0.75)
        self.assertEqual(report.hit_rate, 1.0)
        self.assertEqual(len(report.report_sha256), 64)

    def test_evaluates_the_real_yuki_lexical_memory_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = VectorMemory(Path(directory) / "memory.json")
            deployment = memory.remember("deployment guide describes safe release process", category="note")
            memory.remember("recipe for vegetable soup", category="note")
            report = evaluate_vector_memory(
                memory,
                [{"case_id": "deployment", "query": "deployment guide release",
                  "relevant_ids": [deployment["id"]]}],
                k=3,
                evaluated_at="2026-12-07T10:00:00+00:00",
            )
            self.assertEqual(report.retriever_id, "yuki-lexical-memory")
            self.assertEqual(report.mean_recall_at_k, 1.0)
            self.assertEqual(report.hit_rate, 1.0)

    def test_misses_are_counted_without_fabricating_relevance(self):
        report = evaluate_retriever(
            self.cases, lambda query, limit: [{"id": "unrelated"}],
            benchmark_id="knowledge-core", retriever_id="lexical-v1", k=5,
            evaluated_at="2026-12-07T10:00:00+00:00",
        )
        self.assertEqual(report.hit_rate, 0.0)
        self.assertEqual(report.mean_recall_at_k, 0.0)
        self.assertEqual(report.mean_reciprocal_rank, 0.0)
        self.assertEqual(report.mean_ndcg_at_k, 0.0)

    def test_report_does_not_retain_queries_or_document_ids(self):
        report = evaluate_retriever(
            self.cases, lambda query, limit: [{"id": "doc-deploy"}],
            benchmark_id="knowledge-core", retriever_id="lexical-v1", k=3,
            evaluated_at="2026-12-07T10:00:00+00:00",
        )
        serialized = report.to_json()
        self.assertNotIn("where is the deployment guide", serialized)
        self.assertNotIn("doc-deploy", serialized)
        self.assertNotIn("doc-security", serialized)
        self.assertIn("query_sha256", serialized)

    def test_results_are_order_independent_and_digest_is_stable(self):
        search = lambda query, limit: [{"id": "doc-security"}]
        first = evaluate_retriever(
            self.cases, search, benchmark_id="knowledge-core",
            retriever_id="lexical-v1", evaluated_at="2026-12-07T10:00:00+00:00",
        )
        second = evaluate_retriever(
            reversed(self.cases), search, benchmark_id="knowledge-core",
            retriever_id="lexical-v1", evaluated_at="2026-12-07T10:00:00+00:00",
        )
        self.assertEqual(first.report_sha256, second.report_sha256)

    def test_rejects_duplicate_retrieved_ids_and_invalid_adapter_output(self):
        for output in (
            [{"id": "same"}, {"id": "same"}],
            [{"name": "missing id"}],
            "not-a-result-list",
            [{"id": "invalid id with spaces"}],
        ):
            with self.subTest(output=output):
                with self.assertRaises(RetrievalEvaluationError):
                    evaluate_retriever(
                        self.cases[:1], lambda query, limit: output,
                        benchmark_id="knowledge-core", retriever_id="test", k=3,
                    )

    def test_rejects_bad_cases_and_bounds(self):
        bad_cases = [
            [],
            [{"case_id": "a", "query": "q", "relevant_ids": []}],
            [{"case_id": "a", "query": "q", "relevant_ids": ["same", "same"]}],
            [{"case_id": "a", "query": "q", "relevant_ids": ["doc"], "extra": True}],
            [{"case_id": "a", "query": " ", "relevant_ids": ["doc"]}],
            [{"case_id": "a", "query": "q", "relevant_ids": ["doc"]},
             {"case_id": "a", "query": "q2", "relevant_ids": ["doc"]}],
        ]
        for cases in bad_cases:
            with self.subTest(cases=cases):
                with self.assertRaises(RetrievalEvaluationError):
                    evaluate_retriever(
                        cases, lambda query, limit: [],
                        benchmark_id="knowledge-core", retriever_id="test",
                    )
        with self.assertRaises(RetrievalEvaluationError):
            evaluate_retriever(self.cases, lambda query, limit: [], benchmark_id="x",
                               retriever_id="y", k=0)
        with self.assertRaises(RetrievalEvaluationError):
            evaluate_retriever(self.cases, lambda query, limit: [], benchmark_id="x",
                               retriever_id="y", evaluated_at="2026-12-07T10:00:00")

    def test_case_iterator_is_bounded(self):
        visited = []
        def unbounded():
            for index in range(500):
                visited.append(index)
                yield {"case_id": f"case-{index}", "query": "query", "relevant_ids": ["doc"]}
        with self.assertRaises(RetrievalEvaluationError):
            evaluate_retriever(
                unbounded(), lambda query, limit: [],
                benchmark_id="bounded", retriever_id="test",
            )
        self.assertEqual(len(visited), 201)

    def test_report_integrity_verifier_accepts_valid_report(self):
        report = evaluate_retriever(
            self.cases,
            lambda query, limit: [{"id": "doc-deploy"}] if "deployment" in query
            else [{"id": "doc-security"}],
            benchmark_id="knowledge-core", retriever_id="lexical-v1", k=3,
            evaluated_at="2026-12-07T10:00:00+00:00",
        )
        self.assertTrue(validate_retrieval_report(report))

    def test_report_integrity_verifier_rejects_tampered_aggregates_and_cases(self):
        report = evaluate_retriever(
            self.cases, lambda query, limit: [{"id": "doc-security"}],
            benchmark_id="knowledge-core", retriever_id="lexical-v1", k=3,
            evaluated_at="2026-12-07T10:00:00+00:00",
        )
        with self.assertRaisesRegex(RetrievalEvaluationError, "aggregate"):
            validate_retrieval_report(replace(report, hit_rate=1.0))
        changed_case = replace(report.cases[0], relevant_retrieved_count=1)
        with self.assertRaises(RetrievalEvaluationError):
            validate_retrieval_report(replace(
                report, cases=(changed_case, *report.cases[1:]),
            ))

    def test_report_integrity_verifier_rejects_impossible_ranking_credit(self):
        report = evaluate_retriever(
            self.cases,
            lambda query, limit: [{"id": "doc-deploy"}] if "deployment" in query
            else [{"id": "doc-security"}],
            benchmark_id="knowledge-core", retriever_id="lexical-v1", k=3,
            evaluated_at="2026-12-07T10:00:00+00:00",
        )
        hit_case = report.cases[0]
        self.assertGreater(hit_case.reciprocal_rank, 0.0)
        with self.assertRaisesRegex(RetrievalEvaluationError, "ranking credit"):
            validate_retrieval_report(replace(
                report, cases=(replace(hit_case, reciprocal_rank=0.0), *report.cases[1:]),
            ))
        with self.assertRaisesRegex(RetrievalEvaluationError, "per-case metric"):
            validate_retrieval_report(replace(
                report, cases=(replace(hit_case, ndcg_at_k=float("nan")), *report.cases[1:]),
            ))

    def test_report_integrity_verifier_rejects_digest_and_provenance_tampering(self):
        report = evaluate_retriever(
            self.cases, lambda query, limit: [],
            benchmark_id="knowledge-core", retriever_id="lexical-v1", k=3,
            evaluated_at="2026-12-07T10:00:00+00:00",
        )
        with self.assertRaisesRegex(RetrievalEvaluationError, "digest mismatch"):
            validate_retrieval_report(replace(report, report_sha256="0" * 64))
        with self.assertRaisesRegex(RetrievalEvaluationError, "provenance"):
            validate_retrieval_report(replace(report, verified=True))

    def test_adapter_exceptions_are_redacted(self):
        def fail(query, *, limit):
            raise RuntimeError("private document content")
        with self.assertRaisesRegex(RetrievalEvaluationError, "retriever adapter failed") as caught:
            evaluate_retriever(
                self.cases[:1], fail, benchmark_id="knowledge-core",
                retriever_id="test",
            )
        self.assertNotIn("private document content", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
