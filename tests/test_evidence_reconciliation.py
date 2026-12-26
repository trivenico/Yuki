import unittest

from core.evidence_reconciliation import reconcile_evidence


class EvidenceReconciliationTests(unittest.TestCase):
    def test_same_claim_with_different_values_is_preserved_and_flagged(self):
        result = reconcile_evidence([
            {"claim_key": "deployment.region", "claim_value": "London", "source": "owner_memory", "text": "Region preference is London."},
            {"claim_key": "deployment.region", "claim_value": "Paris", "source": "task_result", "text": "Deployment target is Paris."},
        ])
        self.assertEqual([item["claim_value"] for item in result], ["London", "Paris"])
        self.assertEqual([item["conflict_status"] for item in result], ["conflicting", "conflicting"])
        self.assertTrue(all(item["conflict_resolution"] == "none_selected" for item in result))
        self.assertTrue(all(item["conflict_alternative_count"] == 1 for item in result))

    def test_identical_claim_values_from_multiple_sources_are_not_conflicts(self):
        result = reconcile_evidence([
            {"claim_key": "deployment.region", "claim_value": "London", "source": "owner_memory", "text": "Saved region."},
            {"claim_key": "deployment.region", "claim_value": " london ", "source": "conversation_continuity", "text": "Earlier region statement."},
        ])
        self.assertEqual(len(result), 2)
        self.assertTrue(all(item["conflict_status"] == "consistent_with_supplied_evidence" for item in result))

    def test_conflict_comparison_is_scoped_to_explicit_claim_key(self):
        result = reconcile_evidence([
            {"claim_key": "billing.region", "claim_value": "London", "source": "owner_memory", "text": "Billing."},
            {"claim_key": "deployment.region", "claim_value": "Paris", "source": "task_result", "text": "Deployment."},
        ])
        self.assertEqual([item["conflict_status"] for item in result], ["consistent_with_supplied_evidence"] * 2)

    def test_reconciliation_never_drops_records_or_uses_recency_to_choose_winner(self):
        result = reconcile_evidence([
            {"claim_key": "service.status", "claim_value": "healthy", "source": "owner_memory", "text": "Old status."},
            {"claim_key": "service.status", "claim_value": "degraded", "source": "task_result", "text": "New status."},
        ])
        self.assertEqual(len(result), 2)
        self.assertEqual({item["claim_value"] for item in result}, {"healthy", "degraded"})
        self.assertEqual({item["conflict_resolution"] for item in result}, {"none_selected"})

    def test_malformed_evidence_fails_closed(self):
        malformed = [
            {"claim_key": "Bad Key", "claim_value": "x", "source": "owner_memory", "text": "x"},
            {"claim_key": "valid.key", "claim_value": "x", "source": "Owner-Memory", "text": "x"},
            {"claim_key": "valid.key", "claim_value": "", "source": "owner_memory", "text": "x"},
            {"claim_key": "valid.key", "claim_value": "x", "source": "owner_memory", "text": ""},
        ]
        for record in malformed:
            with self.subTest(record=record), self.assertRaises(ValueError):
                reconcile_evidence([record])

    def test_reconciliation_bounds_input_cardinality(self):
        records = [{"claim_key": "a", "claim_value": "x", "source": "memory", "text": "x"}] * 2
        with self.assertRaisesRegex(ValueError, "configured limit"):
            reconcile_evidence(records, max_records=1)

    def test_reconciliation_rejects_non_collection_input(self):
        with self.assertRaises(TypeError):
            reconcile_evidence(iter(()))

    def test_temporal_evidence_is_copied_as_bounded_json_data(self):
        metadata = {"observed_at": "2026-12-26T00:00:00Z", "source_ids": ["a", "b"]}
        result = reconcile_evidence([{
            "claim_key": "service.status", "claim_value": "healthy",
            "source": "task_result", "text": "Status checked.",
            "temporal_evidence": metadata,
        }])
        metadata["source_ids"].append("mutated")
        self.assertEqual(result[0]["temporal_evidence"]["source_ids"], ["a", "b"])

    def test_temporal_evidence_rejects_opaque_and_non_finite_values(self):
        base = {"claim_key": "service.status", "claim_value": "healthy",
                "source": "task_result", "text": "Status checked."}
        for metadata in ({"opaque": object()}, {"not_finite": float("nan")},
                         {1: "non-string key"}, ["not", "an", "object"]):
            with self.subTest(metadata=metadata), self.assertRaises(ValueError):
                reconcile_evidence([{**base, "temporal_evidence": metadata}])

    def test_temporal_evidence_rejects_excessive_depth_and_size(self):
        base = {"claim_key": "service.status", "claim_value": "healthy",
                "source": "task_result", "text": "Status checked."}
        deep = {"a": {"b": {"c": {"d": {"e": {"f": {"g": "too deep"}}}}}}}
        oversized = {"payload": "x" * 17000}
        for metadata in (deep, oversized):
            with self.subTest(metadata_type=type(metadata)), self.assertRaises(ValueError):
                reconcile_evidence([{**base, "temporal_evidence": metadata}])


if __name__ == "__main__":
    unittest.main()
