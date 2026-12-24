"""Tests for fail-closed specialist capability readiness reporting."""
import unittest

from automation.capability_readiness import (
    CapabilityRuntimeEvidence,
    build_capability_readiness_report,
)


class CapabilityReadinessTests(unittest.TestCase):
    def test_empty_evidence_keeps_catalog_planned(self):
        report = build_capability_readiness_report()
        self.assertEqual(report["total"], 100)
        self.assertEqual(
            report["counts"],
            {"planned": 100, "registered": 0, "validated": 0},
        )
        self.assertEqual(report["executable_count"], 0)

    def test_handler_registration_alone_is_not_execution(self):
        report = build_capability_readiness_report({
            "backend-engineer": CapabilityRuntimeEvidence(handler_registered=True),
        })
        item = next(
            entry for entry in report["entries"]
            if entry.capability_id == "backend-engineer"
        )
        self.assertEqual(item.readiness, "registered")
        self.assertFalse(item.executable)
        self.assertIn("no_real_side_effect_capability", item.reasons)

    def test_all_independent_proofs_are_required(self):
        report = build_capability_readiness_report({
            "backend-engineer": CapabilityRuntimeEvidence(True, True, True, True, True),
        })
        item = next(
            entry for entry in report["entries"]
            if entry.capability_id == "backend-engineer"
        )
        self.assertEqual(item.readiness, "validated")
        self.assertTrue(item.executable)
        self.assertEqual(report["executable_count"], 1)

    def test_missing_audit_proof_fails_closed(self):
        report = build_capability_readiness_report({
            "backend-engineer": CapabilityRuntimeEvidence(True, True, False, True, True),
        })
        item = next(
            entry for entry in report["entries"]
            if entry.capability_id == "backend-engineer"
        )
        self.assertEqual(item.readiness, "registered")
        self.assertIn("audit_not_verified", item.reasons)

    def test_evidence_flags_must_be_actual_booleans(self):
        with self.assertRaises(ValueError):
            CapabilityRuntimeEvidence(handler_registered=1)

    def test_unknown_capability_is_rejected(self):
        with self.assertRaises(ValueError):
            build_capability_readiness_report({
                "unknown-agent": CapabilityRuntimeEvidence(),
            })

    def test_untrusted_mapping_values_are_rejected(self):
        with self.assertRaises(TypeError):
            build_capability_readiness_report({
                "backend-engineer": {"handler_registered": True},
            })

    def test_non_mapping_evidence_is_rejected(self):
        with self.assertRaises(TypeError):
            build_capability_readiness_report([])


if __name__ == "__main__":
    unittest.main()
