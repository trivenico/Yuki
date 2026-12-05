import unittest
from automation.capability_readiness import CapabilityRuntimeEvidence, build_capability_readiness_report

class CapabilityReadinessTests(unittest.TestCase):
    def test_empty_evidence_keeps_all_catalog_entries_planned(self):
        report = build_capability_readiness_report()
        self.assertEqual(report["total"], 100)
        self.assertEqual(report["counts"], {"planned": 100, "registered": 0, "validated": 0})
        self.assertEqual(report["executable_count"], 0)

    def test_registration_alone_does_not_claim_execution(self):
        report = build_capability_readiness_report({"backend-engineer": CapabilityRuntimeEvidence(handler_registered=True)})
        item = next(x for x in report["entries"] if x.capability_id == "backend-engineer")
        self.assertEqual(item.readiness, "registered")
        self.assertFalse(item.executable)
        self.assertIn("no_real_side_effect_capability", item.reasons)

    def test_all_independent_proofs_are_required(self):
        proof = CapabilityRuntimeEvidence(True, True, True, True, True)
        report = build_capability_readiness_report({"backend-engineer": proof})
        item = next(x for x in report["entries"] if x.capability_id == "backend-engineer")
        self.assertEqual(item.readiness, "validated")
        self.assertTrue(item.executable)
        self.assertEqual(report["executable_count"], 1)

    def test_missing_audit_proof_fails_closed(self):
        proof = CapabilityRuntimeEvidence(True, True, False, True, True)
        item = next(x for x in build_capability_readiness_report({"backend-engineer": proof})["entries"] if x.capability_id == "backend-engineer")
        self.assertEqual(item.readiness, "registered")
        self.assertIn("audit_not_verified", item.reasons)

    def test_invalid_evidence_is_rejected(self):
        with self.assertRaises(ValueError):
            CapabilityRuntimeEvidence(handler_registered=1)
        with self.assertRaises(ValueError):
            build_capability_readiness_report({"unknown-agent": CapabilityRuntimeEvidence()})
        with self.assertRaises(TypeError):
            build_capability_readiness_report({"backend-engineer": {"handler_registered": True}})

if __name__ == "__main__":
    unittest.main()
