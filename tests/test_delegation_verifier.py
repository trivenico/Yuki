"""Tests for deterministic delegated evidence integrity verification."""
import hashlib
import unittest

from automation.delegation_verifier import (
    DelegationEvidenceVerifier, EvidenceCriterion,
)


class DelegationEvidenceVerifierTests(unittest.TestCase):
    def test_exact_digest_match_verifies_criterion(self):
        artifact = b"approved release artifact"
        criterion = EvidenceCriterion(
            "release", "artifact-1", hashlib.sha256(artifact).hexdigest(),
        )
        report = DelegationEvidenceVerifier(lambda ref: artifact).verify((criterion,))
        self.assertEqual(report.status, "verified")
        self.assertEqual(report.criteria[0].reason, "exact_digest_match")

    def test_digest_mismatch_fails_closed(self):
        criterion = EvidenceCriterion("release", "artifact-1", "0" * 64)
        report = DelegationEvidenceVerifier(lambda ref: b"changed artifact").verify((criterion,))
        self.assertEqual(report.status, "failed")
        self.assertEqual(report.criteria[0].reason, "digest_mismatch")

    def test_missing_evidence_is_inconclusive_not_verified(self):
        criterion = EvidenceCriterion("release", "artifact-1", "0" * 64)
        def unavailable(_ref):
            raise OSError("private resolver detail")
        report = DelegationEvidenceVerifier(unavailable).verify((criterion,))
        self.assertEqual(report.status, "inconclusive")
        self.assertIsNone(report.criteria[0].observed_sha256)
        self.assertEqual(report.criteria[0].reason, "evidence_unavailable")

    def test_invalid_or_oversized_evidence_is_inconclusive(self):
        criterion = EvidenceCriterion("release", "artifact-1", "0" * 64)
        report = DelegationEvidenceVerifier(lambda ref: "not bytes").verify((criterion,))
        self.assertEqual(report.status, "inconclusive")

    def test_failure_takes_precedence_over_inconclusive(self):
        criteria = (
            EvidenceCriterion("one", "artifact-1", "0" * 64),
            EvidenceCriterion("two", "artifact-2", "0" * 64),
        )
        def resolve(ref):
            if ref == "artifact-1":
                return b"mismatch"
            raise OSError()
        report = DelegationEvidenceVerifier(resolve).verify(criteria)
        self.assertEqual(report.status, "failed")

    def test_duplicate_or_malformed_criteria_are_rejected(self):
        criterion = EvidenceCriterion("release", "artifact-1", "0" * 64)
        verifier = DelegationEvidenceVerifier(lambda ref: b"x")
        with self.assertRaises(ValueError):
            verifier.verify((criterion, criterion))
        with self.assertRaises(ValueError):
            verifier.verify((EvidenceCriterion("release", "../secret", "0" * 64),))

    def test_acceptance_statement_is_bounded_plain_text(self):
        verifier = DelegationEvidenceVerifier(lambda ref: b"x")
        with self.assertRaises(ValueError):
            verifier.verify((EvidenceCriterion("release", "artifact-1", "0" * 64, ""),))
        with self.assertRaises(ValueError):
            verifier.verify((EvidenceCriterion("release", "artifact-1", "0" * 64, "x" * 1001),))
        with self.assertRaises(ValueError):
            verifier.verify((EvidenceCriterion("release", "artifact-1", "0" * 64, "bad\x00statement"),))

    def test_empty_criteria_are_rejected(self):
        with self.assertRaises(ValueError):
            DelegationEvidenceVerifier(lambda ref: b"x").verify(())


if __name__ == "__main__":
    unittest.main()
